"""Backend protocol: the only interface the pipeline uses to read PDFs.

To add a new extraction library, implement this protocol in a new module
under ``pdf2epub/backends/`` and register it in ``backends/__init__.py``.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Protocol

from ..model import OutlineItem, RawPage, Rect


class Backend(Protocol):
    name: str

    def open(self, path: str) -> None: ...

    def close(self) -> None: ...

    def page_count(self) -> int: ...

    def metadata(self) -> Dict[str, str]: ...

    def outline(self) -> List[OutlineItem]: ...

    def page(self, index: int, table_strategy: Optional[str]) -> RawPage: ...

    def render_region(self, index: int, rect: Rect, dpi: int) -> bytes: ...

# Optional methods, used only by the raw export (pdf2epub/rawexport.py). A backend
# that lacks them still converts; the export says what it could not write.
#   embedded_fonts() -> list of {xref, name, type, ext, encoding, embedded, pages, bytes}
#   native_images(index) -> list of {xref, width, height, colorspace, ext, bytes, error}
