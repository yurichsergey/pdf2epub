"""Table cleanup. Detection itself is done by the backend (see backends/)."""

from __future__ import annotations

from typing import List, Optional

from .model import TableRef


def normalise_rows(ref: TableRef) -> Optional[List[List[str]]]:
    """Return clean rows, or None when the detection is probably wrong.

    A usable table has at least two rows and two columns, and most of its
    cells hold text. Short rows are padded so every row has the same width.
    """
    rows = [list(r) for r in ref.rows if any((c or "").strip() for c in r)]
    if len(rows) < 2:
        return None
    width = max(len(r) for r in rows)
    if width < 2:
        return None
    rows = [r + [""] * (width - len(r)) for r in rows]
    cells = [c for r in rows for c in r]
    filled = sum(1 for c in cells if c.strip())
    if filled / max(1, len(cells)) < 0.4:
        return None
    leaders = sum(1 for c in cells if "...." in c)
    if leaders / max(1, filled) > 0.3:
        return None  # contents page with dot leaders, not a table
    return rows
