"""Pipeline orchestration: PDF -> EPUB.

Stages (each one is a separate module; this file only wires them together):

  1. backend.page()           read lines, drawings, images, links, tables
  2. lines                    join fragments that share a baseline
  3. classify                 give each line a role
  4. running heads            drop text inside the header and footer bands
  5. cover                    full-page image on page 1 becomes the cover
  6. figures, tables, callouts, sidebars, annotations, notes -> items
  7. structure                lines -> paragraphs, headings, code, lists
  8. chapters from outline    split the flow at outline entries; generated contents
  9. epub writer              deterministic EPUB 3 package
 10. QA report and optional raw export (--raw-dir)
"""

from __future__ import annotations

import bisect
import hashlib
import html
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import __version__
from . import codenotes
from .backends import get_backend
from .classify import Classifier, body_size
from .epub.writer import Book, Chapter, NavNode, write_epub
from .epub.xhtml import chapter_document, cover_document
from .figures import detect_figures
from .lines import merge_same_baseline
from .model import Line, OutlineItem, RawPage, Rect, Span
from .profile import Profile
from .structure import (
    AnchorBlock, AsideBlock, BlockBuilder, CalloutItem, ContentsBlock, FigureBlock,
    HeadingBlock, LineItem, OtherItem, ParaBlock, Run, TableBlock, TocNode,
    _restore_indent, annotation_paragraph, append_runs, collect_compounds, line_size,
    note_paragraph, runs_from_line, sort_page_items,
)
from .tables import normalise_rows

_PDF_DATE = re.compile(
    r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+-Z])?(\d{2})?'?(\d{2})?'?"
)
BODY_ROLES = ("body", "h1", "h2", "h3", "caption")
EDGE_FRACTION = 0.12     # running heads and page numbers sit in the top and bottom 12 %
ANNOTATION_GAP = 1.5     # x font size between annotation lines that belong together


@dataclass
class ConvertResult:
    output: str
    qa: Dict


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _modified_iso(raw_date: str) -> str:
    """PDF date ``D:YYYYMMDDHHmmSS+HH'mm'`` -> ISO 8601 in UTC. Never uses the clock."""
    m = _PDF_DATE.match(raw_date or "")
    if not m:
        return "1970-01-01T00:00:00Z"
    parts = [int(x) if x else d for x, d in zip(m.groups()[:6], (0, 1, 1, 0, 0, 0))]
    year, month, day, hour, minute, second = parts
    local = datetime(year, max(1, month), max(1, day), hour, minute, second)
    sign, oh, om = m.group(7), m.group(8), m.group(9)
    if sign in ("+", "-") and oh:
        offset = timedelta(hours=int(oh), minutes=int(om or 0))
        local = local - offset if sign == "+" else local + offset
    return local.strftime("%Y-%m-%dT%H:%M:%SZ")


def _mode_x0(lines: Sequence, roles: Sequence[str]) -> float:
    counts: Counter = Counter()
    for line, role in zip(lines, roles):
        if role in BODY_ROLES and line.text.strip():
            counts[round(line.rect.x0)] += 1
    if not counts:
        return 0.0
    return float(counts.most_common(1)[0][0])


def _mode_code_x0(lines: Sequence, roles: Sequence[str]) -> float:
    """Left edge of the listings on this page; lines indented past it get their spaces back."""
    counts: Counter = Counter()
    for line, role in zip(lines, roles):
        if role == "code" and line.text.strip():
            counts[round(line.rect.x0)] += 1
    return float(counts.most_common(1)[0][0]) if counts else 0.0


def _right_edge(lines: Sequence, roles: Sequence[str]) -> float:
    """Right edge of the text column on this page (90th percentile of line ends)."""
    xs = sorted(round(ln.rect.x1, 1) for ln, r in zip(lines, roles) if r in BODY_ROLES and ln.text.strip())
    if len(xs) < 5:
        return 0.0
    return xs[int(0.9 * (len(xs) - 1))]


def _clip(rect: Rect, page_w: float, page_h: float) -> Rect:
    return Rect(max(0.0, rect.x0), max(0.0, rect.y0), min(page_w, rect.x1), min(page_h, rect.y1))


def _split_points(outline: List[OutlineItem]) -> List[Tuple[int, str]]:
    """Outline entries that start a new chapter file."""
    if not outline:
        return []
    split_level = 2 if any(o.level == 1 and o.has_children for o in outline) else 1
    points: List[Tuple[int, str]] = []
    seen_pages: Set[int] = set()
    for o in outline:
        if o.page < 0:
            continue
        is_split = o.level == split_level or (o.level < split_level and not o.has_children)
        if is_split and o.page not in seen_pages:
            seen_pages.add(o.page)
            points.append((o.page, o.title))
    return sorted(points, key=lambda t: t[0])


def build_toc(outline: List[OutlineItem], depth: int, skip: Sequence = ()) -> List[TocNode]:
    """Nested contents tree from the bookmarks, down to ``depth`` levels. Entries whose
    title matches ``skip`` (the contents pages themselves) are left out."""
    root: List[TocNode] = []
    stack: List[Tuple[int, List[TocNode]]] = [(0, root)]
    for o in outline:
        if o.level > depth or any(rx.search(o.title) for rx in skip if rx is not None):
            continue
        node = TocNode(title=o.title, page=o.page if o.page >= 0 else None)
        while stack[-1][0] >= o.level:
            stack.pop()
        stack[-1][1].append(node)
        stack.append((o.level, node.children))
    return root


def _nav_from_outline(outline: List[OutlineItem], file_for_page) -> List[NavNode]:
    root: List[NavNode] = []
    stack: List[Tuple[int, List[NavNode]]] = [(0, root)]
    for o in outline:
        href = None
        if o.page >= 0:
            href = f"text/{file_for_page(o.page)}#pg{o.page + 1}"
        node = NavNode(title=o.title, href=href)
        while stack[-1][0] >= o.level:
            stack.pop()
        stack[-1][1].append(node)
        stack.append((o.level, node.children))
    return root


def _ensure_heading(blocks: List, title: str) -> List:
    """A chapter starts with its title as an h1 unless its opener already has one."""
    if not title or title == "Front matter":
        return blocks
    head = blocks[:8]
    if any(isinstance(b, HeadingBlock) and b.level == 1 for b in head):
        return blocks
    at = 0
    while at < len(blocks) and isinstance(blocks[at], AnchorBlock):
        at += 1
    return blocks[:at] + [HeadingBlock(1, [Run(title)])] + blocks[at:]


def _walk(blocks, fn) -> None:
    for b in blocks:
        if isinstance(b, AsideBlock):
            _walk(b.blocks, fn)
        fn(b)


def _block_texts(blocks) -> Tuple[List[str], List[str]]:
    """(body paragraph texts, every text outside code) for the formatting audit."""
    from .structure import CaptionBlock, FigureBlock as Fig, ListBlock as Lst, TableBlock as Tbl

    paras: List[str] = []
    texts: List[str] = []

    def visit(b) -> None:
        if isinstance(b, ParaBlock):
            t = "".join(r.text for r in b.runs)
            texts.append(t)
            if b.kind in ("p", "aside"):
                paras.append(t)
        elif isinstance(b, (HeadingBlock, CaptionBlock)):
            texts.append("".join(r.text for r in b.runs))
        elif isinstance(b, Lst):
            texts.extend("".join(r.text for r in item) for item in b.items)
        elif isinstance(b, Fig) and b.caption:
            texts.append("".join(r.text for r in b.caption))
        elif isinstance(b, Tbl):
            texts.extend(cell for row in b.rows for cell in row)

    _walk(blocks, visit)
    return paras, texts


_WORD = re.compile(r"[a-z]{3,}")


def _no_hyphens(text: str) -> str:
    """Lower case, with line-end hyphens joined and inner hyphens removed, so that
    "sim-/ply" and "simply" count as the same word on both sides of the audit."""
    text = re.sub(r"-\s*\n\s*", "", text)
    return text.replace("-", "").lower()


def formatting_metrics(paragraphs: List[str], epub_text: str, pdf_text: str) -> Dict:
    """Numbers that show whether the text was rebuilt correctly. Lower is better for the
    first four; recall is the share of the PDF's words that the EPUB contains."""
    lower_start = sum(1 for p in paragraphs if p[:1].islower())
    short = sum(1 for p in paragraphs if len(p.strip()) <= 2)
    hyphen_end = sum(1 for p in paragraphs if p.rstrip().endswith("-"))
    fragment = sum(1 for p in paragraphs if len(p) < 40 and not re.search(r"[.!?:)”\"’]$", p.strip()))
    pdf_words = Counter(_WORD.findall(_no_hyphens(pdf_text)))
    epub_words = Counter(_WORD.findall(_no_hyphens(epub_text)))
    total = sum(pdf_words.values()) or 1
    kept = sum(min(c, epub_words.get(w, 0)) for w, c in pdf_words.items())
    return {
        "paragraphs": len(paragraphs),
        "lowercase_start": lower_start,
        "fragments_under_40_chars": fragment,
        "one_or_two_chars": short,
        "ending_in_hyphen": hyphen_end,
        "word_recall": round(kept / total, 4),
    }


def _count_blocks(blocks, counts: Counter) -> None:
    from .structure import CaptionBlock, CodeBlock, HeadingBlock as H, ListBlock

    def visit(b) -> None:
        if isinstance(b, AsideBlock):
            counts["sidebars" if b.kind == "sidebar" else "callouts"] += 1
        elif isinstance(b, ParaBlock):
            key = {"note": "notes", "annotation": "annotations"}.get(b.kind, "paragraphs")
            counts[key] += 1
        elif isinstance(b, H):
            counts["headings"] += 1
        elif isinstance(b, CodeBlock):
            counts["code_blocks"] += 1
            if b.caption:
                counts["listings_with_caption"] += 1
        elif isinstance(b, ListBlock):
            counts["lists"] += 1
        elif isinstance(b, FigureBlock):
            counts["figures"] += 1
            if b.caption:
                counts["figures_with_caption"] += 1
        elif isinstance(b, TableBlock):
            counts["tables"] += 1
        elif isinstance(b, CaptionBlock):
            counts["captions_unattached"] += 1
        elif isinstance(b, AnchorBlock):
            counts["anchors"] += 1
        elif isinstance(b, ContentsBlock):
            counts["generated_contents"] += 1

    _walk(blocks, visit)


def _link_counts(blocks, counts: Counter) -> None:
    from .structure import CaptionBlock, ListBlock as Lst

    def runs_of(b) -> List[Run]:
        if isinstance(b, (ParaBlock, HeadingBlock, CaptionBlock)):
            return b.runs
        if isinstance(b, FigureBlock):
            return b.caption or []
        if isinstance(b, Lst):
            return [r for item in b.items for r in item]
        return []

    def visit(b) -> None:
        for r in runs_of(b):
            if r.link:
                counts["links_" + r.link[0]] += 1

    _walk(blocks, visit)


def _unattached_captions(blocks, out: List[str]) -> None:
    from .structure import CaptionBlock

    def visit(b) -> None:
        if isinstance(b, CaptionBlock) and len(out) < 40:
            out.append("".join(r.text for r in b.runs).strip()[:90])

    _walk(blocks, visit)


# --------------------------------------------------------------------------
# the pipeline
# --------------------------------------------------------------------------
def convert(
    pdf_path: str,
    profile: Profile,
    out_path: str,
    backend_name: str = "pymupdf",
    dpi: Optional[int] = None,
    raw_dir: Optional[str] = None,
) -> ConvertResult:
    from .rawexport import write_raw   # imported here: only needed with --raw-dir

    figure_warnings: List[str] = []
    sha = _sha256(pdf_path)
    backend = get_backend(backend_name)
    backend.open(pdf_path)
    try:
        n_pages = backend.page_count()
        meta = backend.metadata()
        outline = backend.outline()
        render_dpi = dpi or profile.dpi
        table_strategy = profile.table_strategy

        # 1-2. read every page, join baseline fragments
        raws: List[RawPage] = [backend.page(i, table_strategy) for i in range(n_pages)]
        for raw in raws:
            raw.lines = merge_same_baseline(raw.lines)

        # 3. classify lines
        all_lines = [ln for raw in raws for ln in raw.lines]
        body = body_size(all_lines)
        compounds = collect_compounds(ln.text for ln in all_lines) | set(profile.hyphen_keep)
        clf = Classifier(profile, body)
        roles: List[List[str]] = []
        kinds: List[List[Optional[str]]] = []
        status: List[List[str]] = []
        for raw in raws:
            r_roles, r_kinds = [], []
            for line in raw.lines:
                role, kind = clf.line_role(line)
                r_roles.append(role)
                r_kinds.append(kind)
            roles.append(r_roles)
            kinds.append(r_kinds)
            status.append(["flow"] * len(raw.lines))

        # 4. running heads and page numbers: text in the top and bottom bands
        dropped_samples: List[str] = []
        dropped_count = 0
        for p, raw in enumerate(raws):
            H = raw.height
            for i, line in enumerate(raw.lines):
                if roles[p][i] == "ignore":
                    continue
                in_band = (
                    (profile.running_head_top > 0 and line.rect.y1 <= profile.running_head_top)
                    or (profile.running_head_bottom > 0 and line.rect.y0 >= H - profile.running_head_bottom)
                )
                text = line.text.strip()
                is_number = bool(profile.page_number_re and profile.page_number_re.search(text))
                is_pattern = any(rx.search(text) for rx in profile.running_head_patterns if rx)
                near_edge = line.rect.y1 <= H * EDGE_FRACTION or line.rect.y0 >= H * (1 - EDGE_FRACTION)
                if in_band or (near_edge and (is_number or is_pattern)):
                    roles[p][i] = "ignore"
                    status[p][i] = "dropped:running-head"
                    dropped_count += 1
                    if len(dropped_samples) < 12:
                        dropped_samples.append(f"p{p + 1}: {text[:70]}")

        # 5. cover: a full-page image on the first page
        cover_name: Optional[str] = None
        images: Dict[str, bytes] = {}
        cover_page_skipped = False
        if profile.cover and n_pages:
            p0 = raws[0]
            page_area = p0.width * p0.height
            big = [im for im in p0.images if im.rect.area > 0.6 * page_area]
            if big:
                rect = _clip(big[0].rect, p0.width, p0.height)
                images["cover.png"] = backend.render_region(0, rect, min(render_dpi, 200))
                cover_name = "cover.png"
                cover_page_skipped = True
                for i in range(len(roles[0])):
                    roles[0][i] = "ignore"
                    status[0][i] = "cover"

        # 6. split points, anchors, chapter openers
        split = _split_points(outline)
        split_map = {page: title for page, title in split}
        link_targets: Set[int] = set()
        if profile.links:
            for raw in raws:
                for lk in raw.links:
                    if lk.target_page is not None and 0 <= lk.target_page < n_pages:
                        link_targets.add(lk.target_page)
        anchor_pages: Set[int] = {o.page for o in outline if o.page >= 0} | link_targets | set(split_map)

        opener_pages: Set[int] = set()
        if profile.opener_min_size > 0:
            for p, raw in enumerate(raws):
                if any(roles[p][i] == "h1" and line_size(ln) >= profile.opener_min_size
                       for i, ln in enumerate(raw.lines)):
                    opener_pages.add(p)

        # 7. per page: figures, tables, callouts, sidebars, annotations, notes, line items
        page_items: Dict[int, List] = {}
        figure_count = 0
        skipped_clusters = 0
        over_text_regions = 0
        beside_code_regions = 0
        comment_counts: Counter = Counter()
        annotations_left = 0
        art_skipped = 0
        ornaments_skipped = 0
        figure_records: List[Dict] = []
        sidebar_count = 0
        for p, raw in enumerate(raws):
            lines = raw.lines
            r_roles = roles[p]
            r_kinds = kinds[p]
            r_status = status[p]
            links = raw.links if profile.links else []
            right = _right_edge(lines, r_roles)
            code_left = _mode_code_x0(lines, r_roles)
            margin = _mode_x0(lines, r_roles)
            items: List = []
            consumed: Set[int] = set()

            # 7a. figures
            if not (cover_page_skipped and p == 0):
                fig = detect_figures(raw, lines, r_roles, r_kinds, profile)
                skipped_clusters += fig.skipped_clusters
                ornaments_skipped += fig.skipped_ornaments
                over_text_regions += fig.skipped_over_text
                beside_code_regions += fig.skipped_beside_code
                consumed |= fig.consumed
                for i in fig.consumed:
                    r_status[i] = "consumed:figure"
                for region in fig.figures:
                    if p in opener_pages and profile.opener_skip_art and not region.labelled:
                        art_skipped += 1
                        continue   # decorative numeral beside a chapter title
                    figure_count += 1
                    rect = _clip(region.rect.expand(1.0), raw.width, raw.height)
                    name = f"fig-p{p + 1:03d}-{len([r for r in figure_records if r['page'] == p]) + 1:02d}.png"
                    images[name] = backend.render_region(p, rect, render_dpi)
                    caption_runs = None
                    alt = "Figure"
                    caption_text = None
                    if region.caption is not None:
                        caption_runs = runs_from_line(region.caption, links, plain=True)
                        for j in region.caption_extra:
                            append_runs(caption_runs, runs_from_line(lines[j], links, plain=True), hyphenation=False)
                        caption_text = "".join(r.text for r in caption_runs).strip()
                        alt = caption_text[:200]
                    else:
                        figure_warnings.append(f"p{p + 1}: unlabelled figure saved as {name}")
                    block = FigureBlock(image=name, caption=caption_runs, alt=alt)
                    items.append(OtherItem(block=block, y0=rect.y0, page=p,
                                           floating=region.caption is None))
                    figure_records.append({
                        "file": name, "page": p, "rect": [round(rect.x0, 1), round(rect.y0, 1), round(rect.x1, 1), round(rect.y1, 1)],
                        "labelled": region.labelled, "caption": caption_text,
                        "caption_lines": ([region.caption_index] if region.caption_index is not None else [])
                        + list(region.caption_extra),
                    })

            # 7b. tables (off unless the profile enables them)
            for t in raw.tables:
                rows = normalise_rows(t)
                if rows is None:
                    continue
                if any(r_roles[i] in ("code", "caption") and t.rect.contains_point(*line.rect.center)
                       for i, line in enumerate(lines)):
                    continue
                for i, line in enumerate(lines):
                    if t.rect.contains_point(*line.rect.center) and i not in consumed:
                        consumed.add(i)
                        r_status[i] = "consumed:table"
                items.append(OtherItem(block=TableBlock(rows=rows), y0=t.rect.y0, page=p))

            # 7c. callout boxes: a drawing that encloses a callout label
            boxes_used: Set[Tuple[float, float, float, float]] = set()
            for i, line in enumerate(lines):
                if i in consumed or r_roles[i] == "ignore" or not clf.is_callout_label(line.text):
                    continue
                cx, cy = line.rect.center
                candidates = [
                    d for d in raw.drawings
                    if d.contains_point(cx, cy) and d.width >= 80 and d.height >= 16
                ]
                if not candidates:
                    continue
                box = min(candidates, key=lambda d: d.area)
                key = (round(box.x0, 1), round(box.y0, 1), round(box.x1, 1), round(box.y1, 1))
                if key in boxes_used:
                    continue
                boxes_used.add(key)
                members = [j for j, other in enumerate(lines)
                           if j not in consumed and r_roles[j] != "ignore"
                           and box.contains_point(*other.rect.center)]
                if not members:
                    continue
                margin_box = min(lines[j].rect.x0 for j in members)
                member_items = [
                    LineItem(line=lines[j], role=r_roles[j], kind=r_kinds[j], page=p,
                             margin=margin_box, links=links, right=right)
                    for j in sorted(members, key=lambda j: (lines[j].rect.y0, lines[j].rect.x0))
                ]
                for j in members:
                    consumed.add(j)
                    r_status[j] = "consumed:callout"
                items.append(CalloutItem(lines=member_items, y0=box.y0, page=p, kind="callout"))

            # 7d. sidebars: any other box that holds body text (may continue from the previous page)
            for box in sorted(raw.drawings, key=lambda d: d.area):
                if box.width < profile.sidebar_min_width or box.height < profile.sidebar_min_height:
                    continue
                if box.area > 0.6 * raw.width * raw.height:
                    continue
                key = (round(box.x0, 1), round(box.y0, 1), round(box.x1, 1), round(box.y1, 1))
                if key in boxes_used:
                    continue
                inside = [j for j, other in enumerate(lines)
                          if j not in consumed and r_roles[j] != "ignore"
                          and box.contains_point(*other.rect.center)]
                if sum(1 for j in inside if r_roles[j] in BODY_ROLES) < 2:
                    continue
                if any(r_roles[j] == "code" for j in inside):
                    continue  # a listing on a grey background, not a sidebar
                boxes_used.add(key)
                members = sorted(inside, key=lambda j: (lines[j].rect.y0, lines[j].rect.x0))
                continued = bool(members) and lines[members[0]].text.strip() == profile.sidebar_continued_label
                for j in members:
                    consumed.add(j)
                    r_status[j] = "consumed:sidebar"
                if continued:
                    members = members[1:]
                if not members:
                    continue
                margin_box = min(lines[j].rect.x0 for j in members)
                member_items = [
                    LineItem(line=lines[j], role=r_roles[j], kind=r_kinds[j], page=p,
                             margin=margin_box, links=links, right=right)
                    for j in members
                ]
                items.append(CalloutItem(lines=member_items, y0=box.y0, page=p,
                                         kind="sidebar", continued=continued))
                sidebar_count += 1

            # 7e. figure lettering that was not absorbed by a picture: annotations. A note
            #     that an arrow or bracket ties to a listing line becomes a comment above
            #     that line; any other note stays a paragraph.
            loose = sorted(
                (i for i in range(len(lines))
                 if i not in consumed and r_roles[i] == "figure_text"),
                key=lambda i: (lines[i].rect.y0, lines[i].rect.x0),
            )
            conns = codenotes.connectors(raw.drawings) if loose else []
            conn_of = {i: codenotes.connector_index(lines[i].rect, conns) for i in loose}
            code_rows = [(i, lines[i].rect) for i in range(len(lines)) if r_roles[i] == "code"]
            group: List[int] = []

            def flush_group() -> None:
                nonlocal annotations_left
                if not group:
                    return
                text = " ".join(lines[i].text.strip() for i in group)
                k = conn_of[group[0]]
                conn = conns[k] if k is not None else None
                box = lines[group[0]].rect
                for i in group[1:]:
                    box = box.union(lines[i].rect)
                hit = codenotes.find_target(box, conn, code_rows)
                if hit is not None:
                    target_idx, how = hit
                    target = lines[target_idx]
                    size = line_size(target)
                    code_text = _restore_indent(target.raw_text.rstrip(), target, size, code_left)
                    indent = len(code_text) - len(code_text.lstrip(" "))
                    comment = codenotes.comment_lines(
                        text, indent, width=profile.listing_comment_width,
                        prefix=profile.listing_comment + " ",
                    )
                    for n, part in enumerate(comment):
                        # just above the target, so the comment sorts before it and
                        # the listing reads top to bottom
                        y0 = target.rect.y0 - 0.5 + 0.01 * n
                        rect = Rect(target.rect.x0, y0, target.rect.x1, y0 + size)
                        note_line = Line(rect=rect, page=p, spans=[Span(
                            text=part, font=target.spans[0].font, size=size, bold=False,
                            italic=False, mono=True, rect=rect)])
                        items.append(LineItem(line=note_line, role="code", kind=None, page=p,
                                              margin=margin, links=links, right=right,
                                              code_left=code_left))
                    comment_counts[how] += 1
                    for i in group:
                        consumed.add(i)
                        r_status[i] = "code-comment"
                else:
                    items.append(OtherItem(block=annotation_paragraph(text),
                                           y0=lines[group[0]].rect.y0, page=p, floating=True))
                    annotations_left += 1
                    for i in group:
                        consumed.add(i)
                        r_status[i] = "annotation"
                group.clear()

            for i in loose:
                if group:
                    prev = lines[group[-1]].rect
                    cur = lines[i].rect
                    gap = cur.y0 - prev.y1
                    same_column = cur.x0 < prev.x1 + 4 and prev.x0 < cur.x1 + 4
                    other_arrow = conn_of[i] != conn_of[group[-1]]
                    if gap > ANNOTATION_GAP * line_size(lines[i]) or not same_column or other_arrow:
                        flush_group()
                group.append(i)
            flush_group()

            # 7f. PDF annotations
            if profile.notes:
                for note in raw.notes:
                    items.append(OtherItem(block=note_paragraph(note.text), y0=note.rect.y0, page=p))

            # 7g. remaining lines
            for i, line in enumerate(lines):
                if i in consumed or r_roles[i] == "ignore":
                    continue
                items.append(LineItem(line=line, role=r_roles[i], kind=r_kinds[i], page=p,
                                      margin=margin, links=links, right=right,
                                      code_left=code_left))
            page_items[p] = sort_page_items(items)

        # 8. flow: split chapters at outline entries, or at h1 when there is no outline
        chapters_built: List[Tuple[str, int, List]] = []
        state: Dict = {"builder": None, "title": "Front matter", "start": 0}

        def new_builder(title: str, start: int) -> None:
            if state["builder"] is not None:
                chapters_built.append((state["title"], state["start"], state["builder"].finish()))
            state["builder"] = BlockBuilder(
                indent_pt=profile.indent_pt,
                line_break_factor=profile.line_break_factor,
                hyphenation=profile.hyphenation,
                is_callout_label=clf.is_callout_label,
                compounds=compounds,
            )
            state["title"] = title
            state["start"] = start

        new_builder("Front matter", 0)
        for p in range(n_pages):
            if p in split_map:
                new_builder(split_map[p], p)
            if p in anchor_pages:
                state["builder"].add_anchor(f"pg{p + 1}")
            for item in page_items.get(p, []):
                if not outline and isinstance(item, LineItem) and item.role == "h1":
                    if any(not isinstance(b, AnchorBlock) for b in state["builder"].blocks):
                        new_builder(_heading_title(item), p)
                state["builder"].feed(item)
        new_builder("", n_pages)
        chapters_built = [c for c in chapters_built if c[2]]

        starts = [start for _, start, _ in chapters_built]
        file_names = [f"chapter-{i + 1:03d}.xhtml" for i in range(len(chapters_built))]

        def file_for_page(page: int) -> str:
            idx = bisect.bisect_right(starts, page) - 1
            return file_names[max(0, idx)]

        def href_for(target: tuple) -> Optional[str]:
            kind, value = target
            if kind == "uri":
                return str(value)
            if kind == "page":
                return f"{file_for_page(int(value))}#pg{int(value) + 1}"
            return None

        # 9. render chapters: generated contents, headings, markup
        out_chapters: List[Chapter] = []
        counts: Counter = Counter()
        unattached: List[str] = []
        paragraphs_all: List[str] = []
        texts_all: List[str] = []
        chapter_dump: List[Dict] = []
        for (title, start, blocks), file_name in zip(chapters_built, file_names):
            if any(p.search(title or "") for p in profile.generated_contents if p is not None):
                depth = 2 if "brief" in (title or "").lower() else 4
                anchors = [b for b in blocks if isinstance(b, AnchorBlock)]
                blocks = anchors + [HeadingBlock(1, [Run(title)]), ContentsBlock(build_toc(outline, depth, profile.generated_contents))]
            else:
                blocks = _ensure_heading(blocks, title)
            _count_blocks(blocks, counts)
            _link_counts(blocks, counts)
            _unattached_captions(blocks, unattached)
            paras, texts = _block_texts(blocks)
            paragraphs_all.extend(paras)
            texts_all.extend(texts)
            doc = chapter_document(title or "Chapter", blocks, href_for, profile.language)
            out_chapters.append(Chapter(file_name=f"text/{file_name}", title=title or "Chapter", xhtml=doc))
            chapter_dump.append({"file": file_name, "title": title, "start_page": start, "blocks": blocks})

        nav = _nav_from_outline(outline, file_for_page) if outline else [
            NavNode(title=c.title, href=f"text/{file_for_page(s)}")
            for c, (_, s, _) in zip(out_chapters, chapters_built)
        ]

        # 10. formatting audit against the PDF's own text (body, headings, captions)
        pdf_text_parts: List[str] = []
        for p, raw in enumerate(raws):
            for i, line in enumerate(raw.lines):
                if roles[p][i] in BODY_ROLES and status[p][i] in ("flow", "consumed:sidebar", "consumed:callout"):
                    pdf_text_parts.append(line.text)
        # measure the shipped XHTML (tags stripped), not the intermediate blocks
        shipped = "\n".join(
            html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<pre.*?</pre>", " ", c.xhtml, flags=re.S)))
            for c in out_chapters
        )
        formatting = formatting_metrics(paragraphs_all, shipped, "\n".join(pdf_text_parts))
        code_with_prose = 0
        annotation_with_code = 0
        for p, raw in enumerate(raws):
            for i, ln in enumerate(raw.lines):
                st = status[p][i]
                if roles[p][i] == "code" and st == "flow":
                    if any(not sp.mono and len(sp.text.strip()) > 3 for sp in ln.spans):
                        code_with_prose += 1
                if st == "annotation" and any(sp.mono and sp.text.strip() for sp in ln.spans):
                    annotation_with_code += 1
        formatting["code_lines_with_prose"] = code_with_prose
        formatting["annotation_lines_with_code"] = annotation_with_code

        cover_xhtml = cover_document(cover_name, profile.language) if cover_name else None
        title = profile.title or (meta.get("title") or "").strip() or Path(pdf_path).stem
        author = profile.author or (meta.get("author") or "").strip() or "Unknown"
        book = Book(
            title=title,
            author=author,
            language=profile.language,
            source_sha256=sha,
            modified=_modified_iso(meta.get("modDate", "")),
            chapters=out_chapters,
            nav=nav,
            images=images,
            cover_image=cover_name,
            cover_xhtml=cover_xhtml,
        )
        out_dir = Path(out_path).parent
        out_dir.mkdir(parents=True, exist_ok=True)
        identifier = write_epub(out_path, book)

        qa = {
            "tool": f"pdf2epub {__version__}",
            "input": Path(pdf_path).name,
            "input_sha256": sha,
            "output": Path(out_path).name,
            "backend": backend_name,
            "profile": profile.name,
            "profile_sources": [Path(s).name for s in profile.source_files],
            "identifier": identifier,
            "pages": n_pages,
            "body_font_size": body,
            "outline_entries": len(outline),
            "chapters": len(out_chapters),
            "cover": bool(cover_name),
            "counts": dict(sorted(counts.items())),
            "formatting": formatting,
            "figures_extracted": figure_count,
            "figure_regions_skipped": skipped_clusters,
            "figure_regions_over_text": over_text_regions,
            "figure_regions_beside_code": beside_code_regions,
            "code_comments": dict(sorted(comment_counts.items())),
            "annotations_left_as_paragraphs": annotations_left,
            "chapter_opener_art_skipped": art_skipped,
            "ornaments_skipped": ornaments_skipped,
            "sidebars_found": sidebar_count,
            "unattached_caption_samples": unattached[:40],
            "running_head_lines_dropped": dropped_count,
            "running_head_samples": dropped_samples,
            "unmatched_fonts": [
                {"font": k.rsplit(" ", 1)[0], "size": k.rsplit(" ", 1)[1], "chars": v}
                for k, v in clf.unmatched_fonts.most_common(25)
            ],
            "warnings": figure_warnings[:200],
            "images": len(images),
        }

        if raw_dir:
            write_raw(
                raw_dir,
                backend=backend,
                pdf_path=pdf_path,
                raws=raws,
                roles=roles,
                kinds=kinds,
                status=status,
                figures=figure_records,
                chapters=chapter_dump,
                images=images,
                outline=outline,
                qa=qa,
            )
            qa["raw_dir"] = str(Path(raw_dir))
        return ConvertResult(output=out_path, qa=qa)
    finally:
        backend.close()


def _heading_title(item: LineItem) -> str:
    return item.line.text.strip()
