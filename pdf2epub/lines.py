"""Join text fragments that sit on the same baseline.

Some PDF producers emit one line as several fragments (for example
"Listing 2.1" and its title, or a bold "NOTE" and the text after it). The
backend reports them as separate lines. Joining them by baseline, left to
right, lets classification and captions see the whole line.
"""

from __future__ import annotations

from typing import List

from .model import Line, Rect

_BASELINE_TOL = 0.3  # fraction of the font size
MAX_FRAGMENT_GAP = 3.0  # font sizes; a wider gap is two columns (code and its annotation), not one line


def _column_gap(a: Line, b: Line) -> float:
    if a.rect.x1 <= b.rect.x0:
        return b.rect.x0 - a.rect.x1
    if b.rect.x1 <= a.rect.x0:
        return a.rect.x0 - b.rect.x1
    return 0.0


def _mono(line: Line) -> bool:
    """A line is code when most of its characters are monospace. Code never joins prose:
    a listing and the annotation beside it are separate columns even on one baseline."""
    mono = sum(len(s.text) for s in line.spans if s.mono)
    total = sum(len(s.text) for s in line.spans) or 1
    return mono * 2 > total


def _size(line: Line) -> float:
    return max((s.size for s in line.spans), default=10.0)


def merge_same_baseline(lines: List[Line]) -> List[Line]:
    if len(lines) < 2:
        return list(lines)
    ordered = sorted(lines, key=lambda l: (l.rect.center[1], l.rect.x0))
    groups: List[List[Line]] = []
    for ln in ordered:
        size = _size(ln)
        cy = ln.rect.center[1]
        target = None
        for g in reversed(groups):
            gy = g[0].rect.center[1]
            if cy - gy > 2 * size:
                break
            if abs(cy - gy) <= _BASELINE_TOL * size and all(
                (ln.rect.x1 <= o.rect.x0 + 1 or ln.rect.x0 >= o.rect.x1 - 1)
                and _column_gap(ln, o) <= MAX_FRAGMENT_GAP * size
                and _mono(ln) == _mono(o)
                for o in g
            ):
                target = g
                break
        if target is None:
            groups.append([ln])
        else:
            target.append(ln)

    out: List[Line] = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        spans = sorted((s for ln in g for s in ln.spans), key=lambda s: s.rect.x0)
        rect = g[0].rect
        for ln in g[1:]:
            rect = rect.union(ln.rect)
        out.append(Line(rect=Rect(rect.x0, rect.y0, rect.x1, rect.y1), spans=spans, page=g[0].page))
    out.sort(key=lambda l: (l.rect.y0, l.rect.x0))
    return out
