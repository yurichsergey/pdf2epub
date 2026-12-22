"""Pipeline orchestration: PDF -> EPUB.

Stages (each one is a separate module; this file only wires them together):

  1. backend.page()           read lines, drawings, images, links, tables
  2. classify                 give each line a role
  3. running heads            drop text inside the header and footer bands
  4. cover                    full-page image on page 1 becomes the cover
  5. figures / tables / callouts / notes -> items
  6. structure                lines -> paragraphs, headings, code, lists
  7. chapters from outline    split the flow at outline entries
  8. epub writer              deterministic EPUB 3 package
"""

from __future__ import annotations

import bisect
import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import __version__
from .backends import get_backend
from .classify import Classifier, body_size
from .epub.writer import Book, Chapter, NavNode, write_epub
from .epub.xhtml import chapter_document, cover_document
from .figures import detect_figures
from .lines import merge_same_baseline
from .model import OutlineItem, RawPage, Rect
from .profile import Profile
from .structure import (
    AnchorBlock, BlockBuilder, CalloutItem, FigureBlock, LineItem, OtherItem, TableBlock,
    collect_compounds, note_paragraph, runs_from_line, sort_page_items,
)
from .tables import normalise_rows

_PDF_DATE = re.compile(
    r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([+-Z])?(\d{2})?'?(\d{2})?'?"
)


@dataclass
class ConvertResult:
    output: str
    qa: Dict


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
        if role in ("body", "h1", "h2", "h3", "caption") and line.text.strip():
            counts[round(line.rect.x0)] += 1
    if not counts:
        return 0.0
    return float(counts.most_common(1)[0][0])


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


def _count_blocks(blocks, counts: Counter) -> None:
    from .structure import (
        AnchorBlock, AsideBlock, CaptionBlock, CodeBlock, HeadingBlock, ListBlock, ParaBlock,
    )
    for b in blocks:
        if isinstance(b, AsideBlock):
            counts["callouts"] += 1
            _count_blocks(b.blocks, counts)
            continue
        if isinstance(b, ParaBlock):
            counts["notes" if b.kind == "note" else "paragraphs"] += 1
        elif isinstance(b, HeadingBlock):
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


def _unattached_captions(blocks, out: List[str]) -> None:
    from .structure import AsideBlock, CaptionBlock
    for b in blocks:
        if isinstance(b, AsideBlock):
            _unattached_captions(b.blocks, out)
        elif isinstance(b, CaptionBlock) and len(out) < 40:
            out.append("".join(r.text for r in b.runs).strip()[:90])


def _link_counts(blocks, counts: Counter) -> None:
    from .structure import AsideBlock, ListBlock, ParaBlock, HeadingBlock, CaptionBlock, FigureBlock, TableBlock
    def runs_of(b):
        if isinstance(b, (ParaBlock, HeadingBlock, CaptionBlock)):
            return b.runs
        if isinstance(b, FigureBlock):
            return b.caption or []
        return []
    for b in blocks:
        if isinstance(b, AsideBlock):
            _link_counts(b.blocks, counts)
            continue
        if isinstance(b, ListBlock):
            for item in b.items:
                for r in item:
                    if r.link:
                        counts["links_" + r.link[0]] += 1
            continue
        for r in runs_of(b):
            if r.link:
                counts["links_" + r.link[0]] += 1


def convert(
    pdf_path: str,
    profile: Profile,
    out_path: str,
    backend_name: str = "pymupdf",
    dpi: Optional[int] = None,
) -> ConvertResult:
    warnings: List[str] = []
    sha = _sha256(pdf_path)
    backend = get_backend(backend_name)
    backend.open(pdf_path)
    try:
        n_pages = backend.page_count()
        meta = backend.metadata()
        outline = backend.outline()
        render_dpi = dpi or profile.dpi
        table_strategy = profile.table_strategy

        # 1. read every page through the backend
        raws: List[RawPage] = [backend.page(i, table_strategy) for i in range(n_pages)]
        for raw in raws:
            raw.lines = merge_same_baseline(raw.lines)

        # 2. classify lines
        all_lines = [ln for raw in raws for ln in raw.lines]
        body = body_size(all_lines)
        compounds = collect_compounds(ln.text for ln in all_lines) | set(profile.hyphen_keep)
        clf = Classifier(profile, body)
        roles: List[List[str]] = []
        kinds: List[List[Optional[str]]] = []
        for raw in raws:
            r_roles, r_kinds = [], []
            for line in raw.lines:
                role, kind = clf.line_role(line)
                r_roles.append(role)
                r_kinds.append(kind)
            roles.append(r_roles)
            kinds.append(r_kinds)

        # 3. running heads: band text and page numbers are dropped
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
                near_edge = line.rect.y1 <= H * 0.1 or line.rect.y0 >= H * 0.9
                if in_band or (near_edge and (is_number or is_pattern)):
                    roles[p][i] = "ignore"
                    dropped_count += 1
                    if len(dropped_samples) < 12:
                        dropped_samples.append(f"p{p + 1}: {text[:70]}")

        # 4. cover: a full-page image on the first page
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

        # 5. link targets, outline pages and chapter splits decide anchors
        split = _split_points(outline)
        split_map = {page: title for page, title in split}
        link_targets: Set[int] = set()
        if profile.links:
            for raw in raws:
                for lk in raw.links:
                    if lk.target_page is not None and 0 <= lk.target_page < n_pages:
                        link_targets.add(lk.target_page)
        anchor_pages: Set[int] = {o.page for o in outline if o.page >= 0} | link_targets | set(split_map)

        # 6. figures, tables, callouts, notes and line items per page
        page_items: Dict[int, List] = {}
        figure_count = 0
        skipped_clusters = 0
        over_text_regions = 0
        figure_warnings: List[str] = []
        for p, raw in enumerate(raws):
            lines = raw.lines
            r_roles = roles[p]
            r_kinds = kinds[p]
            links = raw.links if profile.links else []
            items: List = []
            consumed: Set[int] = set()

            if not (cover_page_skipped and p == 0):
                fig = detect_figures(raw, lines, r_roles, r_kinds, profile)
                skipped_clusters += fig.skipped_clusters
                over_text_regions += fig.skipped_over_text
                consumed |= fig.consumed
                for k, region in enumerate(fig.figures, start=1):
                    figure_count += 1
                    rect = _clip(region.rect.expand(1.0), raw.width, raw.height)
                    name = f"fig-p{p + 1:03d}-{k:02d}.png"
                    images[name] = backend.render_region(p, rect, render_dpi)
                    caption_runs = None
                    alt = "Figure"
                    if region.caption is not None:
                        caption_runs = runs_from_line(region.caption, links)
                        alt = region.caption.text.strip()[:200]
                    else:
                        figure_warnings.append(f"p{p + 1}: unlabelled figure saved as {name}")
                    block = FigureBlock(image=name, caption=caption_runs, alt=alt)
                    items.append(OtherItem(block=block, y0=rect.y0, page=p,
                                           floating=region.caption is None))

            # tables
            for t in raw.tables:
                rows = normalise_rows(t)
                if rows is None:
                    continue
                # a listing or a contents page is not a table: reject if code or captions sit inside
                if any(r_roles[i] in ("code", "caption") and t.rect.contains_point(*line.rect.center)
                       for i, line in enumerate(lines)):
                    continue
                for i, line in enumerate(lines):
                    if t.rect.contains_point(*line.rect.center):
                        consumed.add(i)
                items.append(OtherItem(block=TableBlock(rows=rows), y0=t.rect.y0, page=p))

            # callout boxes: a drawing rectangle that encloses a callout label
            boxes_used: Set[int] = set()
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
                members = []
                for j, other in enumerate(lines):
                    if j in consumed or r_roles[j] == "ignore":
                        continue
                    if box.contains_point(*other.rect.center):
                        members.append(j)
                if not members:
                    continue
                margin = min(lines[j].rect.x0 for j in members)
                member_items = [
                    LineItem(line=lines[j], role=r_roles[j], kind=r_kinds[j], page=p,
                             margin=margin, links=links)
                    for j in sorted(members, key=lambda j: (lines[j].rect.y0, lines[j].rect.x0))
                ]
                consumed.update(members)
                items.append(CalloutItem(lines=member_items, y0=box.y0, page=p))

            # PDF annotations
            if profile.notes:
                for note in raw.notes:
                    items.append(OtherItem(block=note_paragraph(note.text), y0=note.rect.y0, page=p))

            # remaining lines
            margin = _mode_x0(lines, r_roles)
            for i, line in enumerate(lines):
                if i in consumed:
                    continue
                role = r_roles[i]
                if role == "ignore":
                    continue
                if role == "figure_text":
                    role = "body"   # lettering outside any figure region stays as text
                items.append(LineItem(line=line, role=role, kind=r_kinds[i], page=p,
                                      margin=margin, links=links))
            page_items[p] = sort_page_items(items)

        # 7. flow: split chapters at outline entries, or at h1 when there is no outline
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
                    # no outline: each top-level heading starts a chapter
                    if any(not isinstance(b, AnchorBlock) for b in state["builder"].blocks):
                        new_builder(_heading_title(item), p)
                state["builder"].feed(item)
        new_builder("", n_pages)
        # the last call only closes the final chapter; drop its empty placeholder
        chapters_built = [c for c in chapters_built if c[2]]

        # file names and page -> file mapping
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

        # 8. render chapters
        out_chapters: List[Chapter] = []
        counts: Counter = Counter()
        unattached: List[str] = []
        for (title, start, blocks), file_name in zip(chapters_built, file_names):
            _count_blocks(blocks, counts)
            _link_counts(blocks, counts)
            _unattached_captions(blocks, unattached)
            doc = chapter_document(title or "Chapter", blocks, href_for, profile.language)
            out_chapters.append(Chapter(file_name=f"text/{file_name}", title=title or "Chapter", xhtml=doc))

        nav = _nav_from_outline(outline, file_for_page) if outline else [
            NavNode(title=c.title, href=f"text/{file_for_page(s)}")
            for c, (_, s, _) in zip(out_chapters, chapters_built)
        ]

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
            "figures_extracted": figure_count,
            "figure_regions_skipped": skipped_clusters,
            "figure_regions_over_text": over_text_regions,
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
        return ConvertResult(output=out_path, qa=qa)
    finally:
        backend.close()


def _heading_title(item: LineItem) -> str:
    return item.line.text.strip()
