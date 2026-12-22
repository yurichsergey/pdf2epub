"""Turn classified lines into logical blocks: paragraphs, headings, code, lists.

The builder reads one item at a time in reading order. It keeps one open
block at a time and decides whether each new line continues that block
(same paragraph, same code listing) or starts a new one, using the vertical
gap between lines, the font size and the first-line indent.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from .model import Line, Span, gap_is_space

BULLETS = ("\uf0a1", "\uf0b7", "•", "▪", "■", "◦", "‣")
CODE_PITCH = 1.25  # baseline distance of listing lines, as a multiple of the font size
_WS = re.compile(r"\s+")
LinkTarget = Tuple[str, Union[int, str]]  # ("page", index) or ("uri", url)


# --------------------------------------------------------------------------
# Block types
# --------------------------------------------------------------------------
@dataclass
class Run:
    text: str
    em: bool = False
    strong: bool = False
    code: bool = False
    link: Optional[LinkTarget] = None


@dataclass
class ParaBlock:
    runs: List[Run]
    kind: str = "p"          # p | aside | note


@dataclass
class HeadingBlock:
    level: int
    runs: List[Run]


@dataclass
class CodeBlock:
    lines: List[str]
    caption: Optional[List[Run]] = None


@dataclass
class ListBlock:
    items: List[List[Run]]


@dataclass
class CaptionBlock:
    kind: str                # figure | listing | table | plain
    runs: List[Run]


@dataclass
class FigureBlock:
    image: str               # file name inside images/
    caption: Optional[List[Run]]
    alt: str


@dataclass
class TableBlock:
    rows: List[List[str]]
    caption: Optional[List[Run]] = None


@dataclass
class AnchorBlock:
    id: str


@dataclass
class AsideBlock:
    blocks: List[object]


Block = Union[
    ParaBlock, HeadingBlock, CodeBlock, ListBlock, CaptionBlock,
    FigureBlock, TableBlock, AnchorBlock, AsideBlock,
]


# --------------------------------------------------------------------------
# Items fed to the builder (built by convert.py)
# --------------------------------------------------------------------------
@dataclass
class LineItem:
    line: Line
    role: str
    kind: Optional[str]
    page: int
    margin: float
    links: Sequence = field(default_factory=list)   # LinkRef list for this page


@dataclass
class OtherItem:
    """figure, table, note or callout group, already resolved to a block.

    ``floating`` items (unlabelled annotations) do not interrupt an open code
    listing. They are placed after the listing closes.
    """
    block: Block
    y0: float
    page: int
    floating: bool = False


@dataclass
class CalloutItem:
    lines: List[LineItem]
    y0: float
    page: int


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\u00ad", "").replace("\u00a0", " ")


LINK_TOLERANCE = 1.5  # pt; link rectangles often sit a little off the glyph boxes


def _target_of(lk) -> Optional[LinkTarget]:
    if lk.uri:
        return ("uri", lk.uri)
    if lk.target_page is not None:
        return ("page", lk.target_page)
    return None


def _link_for(rect, links) -> Optional[LinkTarget]:
    cx, cy = rect.center
    for lk in links:
        if lk.rect.expand(LINK_TOLERANCE).contains_point(cx, cy):
            return _target_of(lk)
    return None


def _segments(sp: Span, links) -> List[Tuple[str, Optional[LinkTarget]]]:
    """Split a span where a link starts or ends. Character positions are estimated
    evenly across the span, which is exact enough for word-level links."""
    text = sp.text
    if not links or not text:
        return [(text, None)]
    hits = [lk for lk in links if lk.rect.expand(LINK_TOLERANCE).intersects(sp.rect)]
    if not hits:
        return [(text, None)]
    n = len(text)
    width = sp.rect.x1 - sp.rect.x0
    cy = sp.rect.center[1]
    out: List[Tuple[str, Optional[LinkTarget]]] = []
    buf = ""
    current: Optional[LinkTarget] = None
    for i, ch in enumerate(text):
        cx = sp.rect.x0 + (i + 0.5) / n * width
        target = None
        for lk in hits:
            if lk.rect.expand(LINK_TOLERANCE).contains_point(cx, cy):
                target = _target_of(lk)
                break
        if target != current and buf:
            out.append((buf, current))
            buf = ""
        current = target
        buf += ch
    if buf:
        out.append((buf, current))
    return out


def runs_from_line(line: Line, links, code_mode: bool = False, plain: bool = False) -> List[Run]:
    """Inline runs for a line. ``plain`` drops bold/italic (headings, captions)."""
    runs: List[Run] = []
    prev: Optional[Span] = None
    for sp in line.spans:
        first = True
        for seg_text, seg_link in _segments(sp, links):
            text = _clean(seg_text)
            if not code_mode:
                text = _WS.sub(" ", text)
                if first and prev is not None and gap_is_space(prev, sp) and runs \
                        and not runs[-1].text.endswith(" ") and not text.startswith(" "):
                    text = " " + text
            first = False
            if text == "":
                continue
            run = Run(
                text=text,
                em=sp.italic and not sp.mono and not plain,
                strong=sp.bold and not sp.mono and not plain,
                code=sp.mono,
                link=seg_link,
            )
            if runs and (runs[-1].em, runs[-1].strong, runs[-1].code, runs[-1].link) == (
                run.em, run.strong, run.code, run.link
            ):
                runs[-1].text += run.text
            else:
                runs.append(run)
        prev = sp
    if not code_mode and runs:
        runs[0].text = runs[0].text.lstrip()
        runs[-1].text = runs[-1].text.rstrip()
        runs = [r for r in runs if r.text]
    return runs


_COMPOUND = re.compile(r"\b([A-Za-z]{2,})-([A-Za-z]{2,})\b")
_TRAILING_HYPHEN_WORD = re.compile(r"([A-Za-z]+)-$")
_LEADING_WORD = re.compile(r"^([A-Za-z]+)")


def collect_compounds(texts: Iterable[str]) -> Set[str]:
    """Hyphenated words seen mid-line in the book, lower-cased ("high-throughput")."""
    found: Set[str] = set()
    for text in texts:
        for m in _COMPOUND.finditer(text):
            found.add(f"{m.group(1)}-{m.group(2)}".lower())
    return found


def append_runs(
    target: List[Run],
    new: List[Run],
    hyphenation: bool,
    compounds: Optional[Set[str]] = None,
) -> None:
    """Append a continuation line. A hyphen at the line end is removed ("sim-" + "ply"),
    unless the book itself writes the word with a hyphen ("high-" + "throughput")."""
    if not new:
        return
    if target:
        last = target[-1]
        if (
            hyphenation
            and not last.code
            and len(last.text) >= 2
            and last.text.endswith("-")
            and last.text[-2].isalpha()
            and new[0].text[:1].islower()
        ):
            left = _TRAILING_HYPHEN_WORD.search(last.text)
            right = _LEADING_WORD.search(new[0].text)
            keep = bool(compounds and left and right and
                        f"{left.group(1)}-{right.group(1)}".lower() in compounds)
            if keep:
                target.extend(new)          # keep the hyphen, no space
                return
            last.text = last.text[:-1]      # "sim-" + "ply" -> "simply"
        elif not last.text.endswith(" ") and not new[0].text.startswith(" "):
            target.append(Run(" "))
    target.extend(new)


def _strip_bullet(runs: List[Run]) -> bool:
    if runs and runs[0].text.lstrip().startswith(BULLETS):
        head = runs[0].text.lstrip()
        runs[0].text = head.lstrip("".join(BULLETS)).lstrip()
        if not runs[0].text:
            runs.pop(0)
        return True
    return False


# --------------------------------------------------------------------------
# The builder
# --------------------------------------------------------------------------
class BlockBuilder:
    def __init__(
        self,
        indent_pt: float,
        line_break_factor: float,
        hyphenation: bool,
        is_callout_label: Callable[[str], bool],
        compounds: Optional[Set[str]] = None,
    ) -> None:
        self.indent_pt = indent_pt
        self.factor = line_break_factor
        self.hyphenation = hyphenation
        self.is_callout_label = is_callout_label
        self.compounds = compounds or set()
        self.blocks: List[Block] = []
        self.cur: Optional[Block] = None
        self._prev_page: Optional[int] = None
        self._prev_y: float = 0.0
        self._floats: List[Block] = []

    # -- public ---------------------------------------------------------
    def add_anchor(self, anchor_id: str) -> None:
        self.blocks.append(AnchorBlock(anchor_id))

    def feed(self, item: Union[LineItem, OtherItem, CalloutItem]) -> None:
        if isinstance(item, LineItem):
            self._feed_line(item)
        elif isinstance(item, CalloutItem):
            self._feed_callout(item)
        elif item.floating and isinstance(self.cur, CodeBlock):
            self._floats.append(item.block)
        else:
            self._close()
            if isinstance(item.block, TableBlock):
                self._take_caption("table", item.block)
            self._flush_floats()
            self.blocks.append(item.block)
            self.cur = None

    def finish(self) -> List[Block]:
        self._close()
        self._flush_floats()
        return self.blocks

    # -- internals ------------------------------------------------------
    def _close(self) -> None:
        self.cur = None

    def _flush_floats(self) -> None:
        if self._floats:
            self.blocks.extend(self._floats)
            self._floats = []

    def _open(self, block: Block) -> None:
        self._flush_floats()
        self.blocks.append(block)
        self.cur = block

    def _take_caption(self, kind: str, block) -> None:
        """Attach the caption block that immediately precedes this block."""
        if self.blocks and isinstance(self.blocks[-1], CaptionBlock) and self.blocks[-1].kind == kind:
            block.caption = self.blocks.pop().runs

    def _gap_ok(self, item: LineItem, size: float) -> bool:
        if self._prev_page is None or item.page != self._prev_page:
            return True
        return (item.line.rect.y0 - self._prev_y) <= self.factor * size

    def _delta(self, item: LineItem) -> Optional[float]:
        """Vertical distance from the previous line on the same page, else None."""
        if self._prev_page is None or item.page != self._prev_page:
            return None
        return item.line.rect.y0 - self._prev_y

    def _indented(self, item: LineItem) -> bool:
        return item.line.rect.x0 - item.margin > self.indent_pt

    def _remember(self, item: LineItem) -> None:
        self._prev_page = item.page
        self._prev_y = item.line.rect.y0

    def _feed_line(self, item: LineItem) -> None:
        line = item.line
        size = next((s.size for s in line.spans if s.text.strip()), line.spans[0].size)
        role = item.role

        if role in ("h1", "h2", "h3"):
            level = int(role[1])
            runs = runs_from_line(line, item.links, plain=True)
            if isinstance(self.cur, HeadingBlock) and self.cur.level == level and self._gap_ok(item, size):
                append_runs(self.cur.runs, runs, hyphenation=False)
            else:
                self._open(HeadingBlock(level, runs))
            self._remember(item)
            return

        if role == "code":
            text = _clean(line.raw_text).rstrip()
            if isinstance(self.cur, CodeBlock):
                # Inside a listing, every vertical gap is a blank line (or more).
                # Keep them so the indentation and layout of the code survive.
                delta = self._delta(item)
                if delta is not None and delta > 1.5 * size * CODE_PITCH:
                    blanks = min(round(delta / (size * CODE_PITCH)) - 1, 20)
                    self.cur.lines.extend([""] * max(0, blanks))
                self.cur.lines.append(text)
            else:
                caption = None
                if self.blocks and isinstance(self.blocks[-1], CaptionBlock) and self.blocks[-1].kind == "listing":
                    caption = self.blocks.pop().runs
                self._open(CodeBlock([text], caption))
            self._remember(item)
            return

        if role == "caption":
            runs = runs_from_line(line, item.links, plain=True)
            kind = item.kind or "plain"
            if isinstance(self.cur, CaptionBlock) and self.cur.kind == kind and self._gap_ok(item, size):
                append_runs(self.cur.runs, runs, hyphenation=False)
            else:
                self._open(CaptionBlock(kind, runs))
            self._remember(item)
            return

        # body text (role "body") from here on
        runs = runs_from_line(line, item.links)
        if not runs:
            self._remember(item)
            return

        if self.is_callout_label(line.text) and not isinstance(self.cur, ListBlock):
            self._open(ParaBlock(runs, kind="aside"))
            self._remember(item)
            return

        if _strip_bullet(runs):
            if not isinstance(self.cur, ListBlock):
                self._open(ListBlock([]))
            self.cur.items.append(runs)
            self._remember(item)
            return

        indented = self._indented(item)
        if isinstance(self.cur, ListBlock) and self.cur.items and not indented and self._gap_ok(item, size):
            append_runs(self.cur.items[-1], runs, self.hyphenation, self.compounds)
        elif isinstance(self.cur, ParaBlock) and self.cur.kind in ("p", "aside") \
                and not indented and self._gap_ok(item, size):
            append_runs(self.cur.runs, runs, self.hyphenation, self.compounds)
        else:
            self._open(ParaBlock(runs, kind="p"))
        self._remember(item)

    def _feed_callout(self, item: CalloutItem) -> None:
        sub = BlockBuilder(self.indent_pt, self.factor, self.hyphenation, self.is_callout_label, self.compounds)
        for li in item.lines:
            sub.feed(li)
        inner = sub.finish()
        self._close()
        self.blocks.append(AsideBlock(inner))
        self.cur = None
        self._prev_page = item.page
        self._prev_y = item.y0


def note_paragraph(text: str) -> ParaBlock:
    return ParaBlock([Run(_clean(text))], kind="note")


def heading_text(blocks: List[Block]) -> str:
    """Plain text of a heading run list, used for TOC fallbacks."""
    for b in blocks:
        if isinstance(b, HeadingBlock):
            return "".join(r.text for r in b.runs).strip()
    return ""


def group_key(item: Union[LineItem, OtherItem, CalloutItem]) -> Tuple[float, float]:
    if isinstance(item, LineItem):
        return (item.line.rect.y0, item.line.rect.x0)
    if isinstance(item, CalloutItem):
        return (item.y0, 0.0)
    return (item.y0, 0.0)


def sort_page_items(items: List[Union[LineItem, OtherItem, CalloutItem]]) -> List[Union[LineItem, OtherItem, CalloutItem]]:
    return sorted(items, key=group_key)
