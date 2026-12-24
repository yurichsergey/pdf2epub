"""Turn classified lines into logical blocks: paragraphs, headings, code, lists.

The builder reads one item at a time in reading order. It keeps one open
block at a time and decides whether each new line continues that block
(same paragraph, same code listing) or starts a new one.

Paragraph rules, in order:
  - a vertical gap larger than ``line_break_factor`` x font size starts a new paragraph;
  - a line indented relative to the previous line starts a new paragraph;
  - a previous line that stops well short of the text column ends the paragraph
    (justified text always fills its lines except the last one);
  - otherwise the line continues the paragraph (hyphenated line ends are joined).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple, Union

from .model import Line, Span, gap_is_space

BULLETS = ("", "", "•", "▪", "■", "◦", "‣")
CODE_PITCH = 1.25        # baseline distance of listing lines, as a multiple of the font size
SENTENCE_END = (".", "!", "?", ":", "”", "’", "\"", ")")
SHORT_LINE_EM = 2.5      # a line ending this many font sizes before the column edge is a paragraph end
LINK_TOLERANCE = 1.5     # pt; link rectangles often sit a little off the glyph boxes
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
    marker: bool = False     # a small step number ("2") that starts an item of an ordered list


@dataclass
class ParaBlock:
    runs: List[Run]
    kind: str = "p"          # p | aside | note | annotation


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
    kind: str = "callout"    # callout | sidebar


@dataclass
class TocNode:
    title: str
    page: Optional[int]
    children: List["TocNode"] = field(default_factory=list)


@dataclass
class ContentsBlock:
    """A generated, clickable contents list built from the PDF bookmarks."""
    nodes: List[TocNode]


Block = Union[
    ParaBlock, HeadingBlock, CodeBlock, ListBlock, CaptionBlock,
    FigureBlock, TableBlock, AnchorBlock, AsideBlock, ContentsBlock,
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
    margin: float            # left edge of body text on this page
    links: Sequence = field(default_factory=list)   # LinkRef list for this page
    right: float = 0.0       # right edge of body text on this page (0 = unknown)
    code_left: float = 0.0   # left edge of listings on this page (0 = unknown)


@dataclass
class OtherItem:
    """figure, table, note or annotation, already resolved to a block.

    ``floating`` items do not interrupt an open code listing. They are placed
    after the listing closes.
    """
    block: Block
    y0: float
    page: int
    floating: bool = False


@dataclass
class CalloutItem:
    """A box (callout or sidebar) whose lines are built into their own block."""
    lines: List[LineItem]
    y0: float
    page: int
    kind: str = "callout"    # callout | sidebar
    continued: bool = False  # a sidebar carried over from the previous page


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return text.replace("­", "").replace(" ", " ")


def line_size(line: Line) -> float:
    """Dominant font size of a line, weighted by characters. Not the first span:
    a line that opens with inline code must not take the code's size."""
    weight: dict = {}
    for s in line.spans:
        n = len(s.text.strip())
        if n:
            weight[s.size] = weight.get(s.size, 0) + n
    if not weight:
        return line.spans[0].size if line.spans else 10.0
    return max(weight, key=lambda k: (weight[k], k))


COURIER_EM = 0.6         # advance width of Courier and its clones, in font sizes


def _restore_indent(text: str, line: Line, size: float, code_left: float) -> str:
    """Some PDFs position an indented listing line by x instead of writing spaces.
    Add the missing leading spaces, measured against the listing's left edge."""
    if not code_left or size <= 0:
        return text
    offset = line.rect.x0 - code_left
    if offset <= 2.0:
        return text
    expected = int(round(offset / (COURIER_EM * size)))
    have = len(text) - len(text.lstrip(" "))
    if expected > have:
        return " " * (expected - have) + text.lstrip(" ")
    return text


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


STEP_RATIO = 0.8   # a step number is set at most this share of the body size


def _is_step(sp: Span, body: float) -> bool:
    text = sp.text.strip()
    return 1 <= len(text) <= 2 and text.isdigit() and sp.size <= STEP_RATIO * body


def runs_from_line(line: Line, links, code_mode: bool = False, plain: bool = False,
                   steps: bool = False) -> List[Run]:
    """Inline runs for a line. ``plain`` drops bold/italic (headings, captions).
    ``steps`` marks small step numbers so that a paragraph can become an ordered list."""
    runs: List[Run] = []
    prev: Optional[Span] = None
    body = line_size(line)
    for sp in line.spans:
        is_step_marker = steps and not code_mode and _is_step(sp, body)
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
                marker=is_step_marker,
            )
            if runs and (runs[-1].em, runs[-1].strong, runs[-1].code, runs[-1].link, runs[-1].marker) == (
                run.em, run.strong, run.code, run.link, run.marker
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
        self._floats: List[Block] = []
        # state of the previous line, used by the paragraph rules
        self._prev_page: Optional[int] = None
        self._prev_y = 0.0
        self._prev_x0 = 0.0
        self._prev_x1 = 0.0
        self._prev_size = 10.0
        self._prev_text = ""
        self._block_size = 10.0   # font size of the open caption
        self._bullet_x0 = 0.0     # left edge of the open list's bullet glyphs
        self._after_float = False  # a picture or table came since the last line
        self._para_lines = 0      # lines in the open paragraph
        self._para_full = 0      # of those, lines that reach the column edge

    # -- public ---------------------------------------------------------
    def add_anchor(self, anchor_id: str) -> None:
        self.blocks.append(AnchorBlock(anchor_id))

    def feed(self, item: Union[LineItem, OtherItem, CalloutItem]) -> None:
        if isinstance(item, LineItem):
            self._feed_line(item)
        elif isinstance(item, CalloutItem):
            self._feed_callout(item)
        elif item.floating and isinstance(self.cur, (CodeBlock, CaptionBlock)):
            # annotations wait until the listing (or its caption) is done
            self._floats.append(item.block)
        else:
            # A picture or table inside running text does not end the paragraph: the text
            # that follows it continues the open paragraph.
            if not isinstance(self.cur, ParaBlock):
                self._close()
            else:
                self._after_float = True
            if isinstance(item.block, TableBlock):
                self._take_caption("table", item.block)
            self._flush_floats()
            self.blocks.append(item.block)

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
        if not isinstance(block, CodeBlock):
            self._flush_floats()   # a listing keeps the annotations waiting until it closes
        self.blocks.append(block)
        self.cur = block

    def _take_caption(self, kind: str, block) -> None:
        """Attach the caption block that immediately precedes this block."""
        if self.blocks and isinstance(self.blocks[-1], CaptionBlock) and self.blocks[-1].kind == kind:
            block.caption = self.blocks.pop().runs

    def _same_page(self, item: LineItem) -> bool:
        return self._prev_page is not None and item.page == self._prev_page

    def _gap_ok(self, item: LineItem, size: float) -> bool:
        if self._after_float:
            # text resumes after a picture or table: it continues the paragraph unless
            # the paragraph had already ended with a sentence
            return not self._prev_text.rstrip().endswith(SENTENCE_END)
        if not self._same_page(item):
            return True
        return (item.line.rect.y0 - self._prev_y) <= self.factor * size

    def _delta(self, item: LineItem) -> Optional[float]:
        """Vertical distance from the previous line on the same page, else None."""
        if not self._same_page(item):
            return None
        return item.line.rect.y0 - self._prev_y

    def _indented(self, item: LineItem) -> bool:
        """Indented relative to the page's text margin (used for lists and page starts)."""
        return item.line.rect.x0 - item.margin > self.indent_pt

    def _starts_paragraph(self, item: LineItem) -> bool:
        """First-line indent relative to the previous line of the same block."""
        if not self._same_page(item):
            return self._indented(item)
        return item.line.rect.x0 > self._prev_x0 + self.indent_pt

    def _full(self, line: Line, size: float, right: float) -> bool:
        return right <= 0 or line.rect.x1 >= right - SHORT_LINE_EM * size

    def _prev_is_short(self, item: LineItem) -> bool:
        """The previous line stops well before the column edge, so it was the last line
        of its paragraph. Only applies to justified text: the lines already in the
        paragraph must mostly reach the edge. Ragged text (for example a copyright
        page) keeps its lines together."""
        if item.right <= 0 or not self._prev_text:
            return False
        if self._prev_text.endswith("-"):
            return False  # a hyphenated break always continues the word
        if self._para_lines < 2 or self._para_full < max(1, 0.5 * self._para_lines):
            return False
        return self._prev_x1 < item.right - SHORT_LINE_EM * self._prev_size

    def _remember(self, item: LineItem, size: float) -> None:
        self._after_float = False
        self._prev_page = item.page
        self._prev_y = item.line.rect.y0
        self._prev_x0 = item.line.rect.x0
        self._prev_x1 = item.line.rect.x1
        self._prev_size = size
        self._prev_text = item.line.text.rstrip()

    def _feed_line(self, item: LineItem) -> None:
        line = item.line
        size = line_size(line)
        role = item.role

        if role in ("h1", "h2", "h3"):
            level = int(role[1])
            runs = runs_from_line(line, item.links, plain=True)
            if isinstance(self.cur, HeadingBlock) and self.cur.level == level and self._gap_ok(item, size):
                append_runs(self.cur.runs, runs, hyphenation=False)
            else:
                self._open(HeadingBlock(level, runs))
            self._remember(item, size)
            return

        if role == "code":
            text = _restore_indent(_clean(line.raw_text).rstrip(), line, size, item.code_left)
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
            self._remember(item, size)
            return

        if role == "caption":
            runs = runs_from_line(line, item.links, plain=True)
            kind = item.kind or "plain"
            if isinstance(self.cur, CaptionBlock) and self.cur.kind == kind and self._gap_ok(item, size):
                append_runs(self.cur.runs, runs, hyphenation=False)
            else:
                self._open(CaptionBlock(kind, runs))
                self._block_size = size
            self._remember(item, size)
            return

        # body text (role "body") from here on
        runs = runs_from_line(line, item.links, steps=True)
        if not runs:
            self._remember(item, size)
            return

        if self.is_callout_label(line.text) and not isinstance(self.cur, ListBlock):
            self._open(ParaBlock(runs, kind="aside"))
            self._remember(item, size)
            return

        if _strip_bullet(runs):
            if not isinstance(self.cur, ListBlock):
                self._open(ListBlock([]))
            self._bullet_x0 = item.line.rect.x0
            self.cur.items.append(runs)
            self._remember(item, size)
            return

        # a caption set in smaller type continues over the next line
        if isinstance(self.cur, CaptionBlock) and self._gap_ok(item, size) \
                and not self._indented(item) and size <= self._block_size + 0.5:
            append_runs(self.cur.runs, runs, hyphenation=False)
            self._remember(item, size)
            return

        if isinstance(self.cur, ListBlock) and self.cur.items and self._gap_ok(item, size) \
                and item.line.rect.x0 > self._bullet_x0 + 4.0:
            # hanging text of the current item (it starts right of the bullet glyph)
            append_runs(self.cur.items[-1], runs, self.hyphenation, self.compounds)
        elif isinstance(self.cur, ParaBlock) and self.cur.kind in ("p", "aside") \
                and self._gap_ok(item, size) \
                and (line.text.lstrip()[:1].islower()
                     or (not self._starts_paragraph(item) and not self._prev_is_short(item))):
            # a line that starts in lower case cannot begin a paragraph: it continues one
            # (this also covers indented step lists that run inside the text)
            append_runs(self.cur.runs, runs, self.hyphenation, self.compounds)
        else:
            self._open(ParaBlock(runs, kind="p"))
            self._para_lines = 0
            self._para_full = 0
        self._para_lines += 1
        self._para_full += 1 if self._full(line, size, item.right) else 0
        self._remember(item, size)

    def _feed_callout(self, item: CalloutItem) -> None:
        sub = BlockBuilder(self.indent_pt, self.factor, self.hyphenation, self.is_callout_label, self.compounds)
        for li in item.lines:
            sub.feed(li)
        inner = sub.finish()
        self._close()
        if item.continued and item.kind == "sidebar":
            # a sidebar that runs over the page break continues the open sidebar
            prev = next((b for b in reversed(self.blocks) if not isinstance(b, AnchorBlock)), None)
            if isinstance(prev, AsideBlock) and prev.kind == "sidebar":
                prev.blocks.extend(inner)
                self._prev_page = item.page
                self._prev_y = item.y0
                return
        self.blocks.append(AsideBlock(inner, kind=item.kind))
        self.cur = None
        self._prev_page = item.page
        self._prev_y = item.y0
        self._prev_text = ""


def note_paragraph(text: str) -> ParaBlock:
    return ParaBlock([Run(_clean(text))], kind="note")


def annotation_paragraph(text: str) -> ParaBlock:
    return ParaBlock([Run(_clean(text))], kind="annotation")


def heading_text(blocks: List[Block]) -> str:
    """Plain text of the first heading, used for fallbacks."""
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
