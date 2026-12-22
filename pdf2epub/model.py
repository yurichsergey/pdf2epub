"""Neutral data types shared by every stage of the pipeline.

Nothing in this module may import a PDF library. Backends translate their
native objects into these types, so the rest of the code never depends on
which extraction library is in use.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    @property
    def center(self) -> tuple:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def contains_point(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    def contains_rect(self, other: "Rect", tol: float = 0.5) -> bool:
        return (
            self.x0 - tol <= other.x0
            and self.y0 - tol <= other.y0
            and self.x1 + tol >= other.x1
            and self.y1 + tol >= other.y1
        )

    def intersects(self, other: "Rect") -> bool:
        return not (
            other.x1 < self.x0
            or other.x0 > self.x1
            or other.y1 < self.y0
            or other.y0 > self.y1
        )

    def union(self, other: "Rect") -> "Rect":
        return Rect(
            min(self.x0, other.x0),
            min(self.y0, other.y0),
            max(self.x1, other.x1),
            max(self.y1, other.y1),
        )

    def expand(self, d: float) -> "Rect":
        return Rect(self.x0 - d, self.y0 - d, self.x1 + d, self.y1 + d)


@dataclass
class Span:
    text: str
    font: str
    size: float
    bold: bool
    italic: bool
    mono: bool
    rect: Rect


SPACE_GAP_EM = 0.15  # a gap wider than this share of the font size is a word space


def gap_is_space(prev: "Span", nxt: "Span") -> bool:
    size = max(prev.size, nxt.size, 1.0)
    return (nxt.rect.x0 - prev.rect.x1) > SPACE_GAP_EM * size


@dataclass
class Line:
    rect: Rect
    spans: List[Span]
    page: int

    @property
    def text(self) -> str:
        """Line text. Spans separated by a visible gap get a space between them."""
        out: List[str] = []
        prev: Optional[Span] = None
        for sp in self.spans:
            if prev is not None and gap_is_space(prev, sp):
                if out and not out[-1].endswith(" ") and not sp.text.startswith(" "):
                    out.append(" ")
            out.append(sp.text)
            prev = sp
        return "".join(out)

    @property
    def raw_text(self) -> str:
        return "".join(s.text for s in self.spans)


@dataclass
class ImageRef:
    rect: Rect
    width_px: int
    height_px: int
    xref: int


@dataclass
class LinkRef:
    rect: Rect
    target_page: Optional[int] = None  # 0-based page index for internal links
    uri: Optional[str] = None          # external link


@dataclass
class TableRef:
    rect: Rect
    rows: List[List[str]]


@dataclass
class NoteRef:
    rect: Rect
    text: str


@dataclass
class RawPage:
    index: int
    width: float
    height: float
    lines: List[Line] = field(default_factory=list)
    drawings: List[Rect] = field(default_factory=list)
    images: List[ImageRef] = field(default_factory=list)
    links: List[LinkRef] = field(default_factory=list)
    tables: List[TableRef] = field(default_factory=list)
    notes: List[NoteRef] = field(default_factory=list)


@dataclass(frozen=True)
class OutlineItem:
    level: int          # 1-based
    title: str
    page: int           # 0-based; -1 when the bookmark has no page
    has_children: bool = False
