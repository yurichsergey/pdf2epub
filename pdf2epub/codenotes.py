"""Listing annotations as code comments.

Some publishers set a note beside a listing and tie it to a code line with an
arrow or a bracket. This module finds the code line a note refers to, so the
note can be written as a comment above that line.

It works on geometry only: the rectangles of drawn parts and the boxes of text
rows. It imports no PDF library, so every backend can use it.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .model import Rect

HAIRLINE_MAX = 1.5   # a drawn rule is thinner than this (pt)
HEAD_MIN = 2.5       # an arrowhead is a small filled shape between these sizes (pt)
HEAD_MAX = 10.0
TOUCH = 0.5          # two drawn parts touch when they overlap by this much (pt)
ATTACH = 10.0        # a note sits within this distance of its connector (pt)
RULE_MIN = 8.0       # a vertical rule is at least this tall (pt)
MAX_PARTS = 12       # a connector has few parts; a grid of rules is not one
MAX_WIDTH = 300.0    # a connector is narrower than a sidebar box (pt)


@dataclass(frozen=True)
class Connector:
    rect: Rect                 # all drawn parts together
    rule: Optional[Rect]       # the vertical rule (bracket or note bar), if any
    heads: Tuple[Rect, ...]    # arrowheads, top to bottom

    @property
    def span(self) -> Rect:
        """The part that runs along the text rows."""
        return self.rule or self.rect


def _is_head(r: Rect) -> bool:
    return HEAD_MIN <= r.width <= HEAD_MAX and HEAD_MIN <= r.height <= HEAD_MAX


def _is_rule(r: Rect) -> bool:
    return min(r.width, r.height) <= HAIRLINE_MAX


def _corners(r: Rect) -> List[Tuple[float, float]]:
    return [(r.x0, r.y0), (r.x0, r.y1), (r.x1, r.y0), (r.x1, r.y1)]


def _joins(a: Rect, b: Rect) -> bool:
    """Two parts belong to one connector when one ends on the other: a corner of one
    lies on the other. A leader that crosses another note's bar does not join it."""
    ae, be = a.expand(TOUCH), b.expand(TOUCH)
    return (any(be.contains_point(x, y) for x, y in _corners(a))
            or any(ae.contains_point(x, y) for x, y in _corners(b)))


def connectors(drawings: Sequence[Rect]) -> List[Connector]:
    """Chains of touching rules and arrowheads. A chain with an arrowhead or a
    vertical rule is a connector; a lone horizontal rule is not."""
    parts = [r for r in drawings if _is_head(r) or _is_rule(r)]
    parent = list(range(len(parts)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            if _joins(parts[i], parts[j]):
                parent[find(j)] = find(i)

    chains: dict = {}
    for i, r in enumerate(parts):
        chains.setdefault(find(i), []).append(r)

    out: List[Connector] = []
    for members in chains.values():
        if len(members) > MAX_PARTS:
            continue
        rect = members[0]
        for r in members[1:]:
            rect = rect.union(r)
        if rect.width > MAX_WIDTH:
            continue
        heads = tuple(sorted((r for r in members if _is_head(r)), key=lambda r: r.y0))
        rules = [r for r in members if _is_rule(r) and r.height >= RULE_MIN]
        if not heads and not rules:
            continue
        rule = None
        for r in rules:   # a merged connector can hold several bars in one column
            rule = r if rule is None else rule.union(r)
        out.append(Connector(rect=rect, rule=rule, heads=heads))
    return out


def connector_index(rect: Rect, conns: Sequence[Connector]) -> Optional[int]:
    """The connector a text row belongs to: it runs alongside the row, and it is the
    nearest one sideways. Two notes can share a column, each with its own bar, so
    the sideways gap decides before the row overlap does."""
    best: Optional[int] = None
    best_key: Optional[Tuple[float, float]] = None
    for k, c in enumerate(conns):
        span = c.span
        overlap = min(span.y1, rect.y1) - max(span.y0, rect.y0)
        if overlap <= 0:
            continue
        gap = max(0.0, rect.x0 - c.rect.x1, c.rect.x0 - rect.x1)
        if gap > ATTACH:
            continue
        key = (gap, -overlap)
        if best_key is None or key < best_key:
            best, best_key = k, key
    return best


def _row_at(y: float, code: Sequence[Tuple[int, Rect]]) -> Optional[int]:
    """The code line whose row holds the height y (nearest centre when several)."""
    hits = [(abs(r.center[1] - y), idx) for idx, r in code if r.y0 - 1 <= y <= r.y1 + 1]
    return min(hits)[1] if hits else None


def _first_overlap(y0: float, y1: float, code: Sequence[Tuple[int, Rect]]) -> Optional[int]:
    for idx, r in code:
        if min(y1, r.y1) - max(y0, r.y0) > 0:
            return idx
    return None


def find_target(group: Rect, conn: Optional[Connector],
                code: Sequence[Tuple[int, Rect]]) -> Optional[Tuple[int, str]]:
    """The code line a note refers to, with how it was found.

    ``code`` holds (line index, box) for the listing lines on the page, top to
    bottom. Returns None when no listing line can be matched.
    """
    if not code:
        return None
    if conn is not None and conn.heads:
        idx = _row_at(conn.heads[0].center[1], code)
        if idx is not None:
            return idx, "arrow"
    if conn is not None:
        span = conn.span
        idx = _first_overlap(span.y0, span.y1, code)
        if idx is not None:
            return idx, "bracket"
    idx = _first_overlap(group.y0, group.y1, code)
    if idx is not None:
        return idx, "position"
    return None


def comment_lines(text: str, indent: int, width: int = 60, prefix: str = "// ") -> List[str]:
    """The note as comment lines at the same indent as the code it annotates.
    Each line, indent and prefix included, stays within ``width`` characters."""
    body = textwrap.wrap(" ".join(text.split()), width=max(20, width - indent - len(prefix)))
    pad = " " * indent
    return [pad + prefix + part for part in body]
