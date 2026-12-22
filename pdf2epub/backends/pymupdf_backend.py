"""PyMuPDF (AGPL) implementation of the Backend protocol.

This is the only module that imports ``pymupdf``. Licence note: PyMuPDF is
AGPL-3.0 or commercial. Distributing software that uses it may require the
AGPL or a commercial licence. A pdfminer.six + pypdfium2 backend is planned.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

import pymupdf

from ..model import (
    ImageRef,
    Line,
    LinkRef,
    NoteRef,
    OutlineItem,
    RawPage,
    Rect,
    Span,
    TableRef,
)

_BOLD_NAME = re.compile(r"Bold|Demi|Black|Heavy|Semibold", re.I)
_ITALIC_NAME = re.compile(r"Italic|Oblique", re.I)
_MONO_NAME = re.compile(r"Courier|Mono|Consol|Menlo", re.I)
_NOTE_TYPES = {"Text", "FreeText", "Highlight", "Underline", "StrikeOut", "Squiggly"}


def _rect(r) -> Rect:
    return Rect(float(r[0]), float(r[1]), float(r[2]), float(r[3]))


class PyMuPDFBackend:
    name = "pymupdf"

    def __init__(self) -> None:
        self._doc: Optional[pymupdf.Document] = None
        self._names: Optional[Dict[str, int]] = None

    # -- lifecycle -------------------------------------------------------
    def open(self, path: str) -> None:
        self._doc = pymupdf.open(path)

    def close(self) -> None:
        if self._doc is not None:
            self._doc.close()
            self._doc = None

    @property
    def doc(self) -> pymupdf.Document:
        if self._doc is None:
            raise RuntimeError("backend has no open document")
        return self._doc

    # -- document level --------------------------------------------------
    def page_count(self) -> int:
        return len(self.doc)

    def metadata(self) -> Dict[str, str]:
        return {k: (v or "") for k, v in self.doc.metadata.items()}

    def outline(self) -> List[OutlineItem]:
        raw = self.doc.get_toc(simple=True)
        items: List[OutlineItem] = []
        for i, (level, title, page) in enumerate(raw):
            has_children = i + 1 < len(raw) and raw[i + 1][0] > level
            items.append(
                OutlineItem(
                    level=int(level),
                    title=str(title).strip(),
                    page=int(page) - 1 if page and page > 0 else -1,
                    has_children=has_children,
                )
            )
        return items

    # -- page level ------------------------------------------------------
    def page(self, index: int, table_strategy: Optional[str] = None) -> RawPage:
        page = self.doc[index]
        raw = RawPage(index=index, width=page.rect.width, height=page.rect.height)
        raw.lines = self._lines(page, index)
        raw.drawings = self._drawings(page)
        raw.images = self._images(page)
        raw.links = self._links(page)
        raw.notes = self._notes(page)
        if table_strategy:
            raw.tables = self._tables(page, table_strategy)
        return raw

    def render_region(self, index: int, rect: Rect, dpi: int) -> bytes:
        page = self.doc[index]
        clip = pymupdf.Rect(rect.x0, rect.y0, rect.x1, rect.y1)
        pix = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
        return pix.tobytes("png")

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _lines(page, index: int) -> List[Line]:
        out: List[Line] = []
        data = page.get_text("dict")
        for block in data["blocks"]:
            if block.get("type") != 0:
                continue
            for ln in block["lines"]:
                spans: List[Span] = []
                for sp in ln["spans"]:
                    font = sp.get("font", "")
                    flags = int(sp.get("flags", 0))
                    spans.append(
                        Span(
                            text=sp.get("text", ""),
                            font=font,
                            size=round(float(sp.get("size", 0.0)), 2),
                            bold=bool(flags & 16) or bool(_BOLD_NAME.search(font)),
                            italic=bool(flags & 2) or bool(_ITALIC_NAME.search(font)),
                            mono=bool(flags & 8) or bool(_MONO_NAME.search(font)),
                            rect=_rect(sp["bbox"]),
                        )
                    )
                if spans:
                    out.append(Line(rect=_rect(ln["bbox"]), spans=spans, page=index))
        return out

    @staticmethod
    def _drawings(page) -> List[Rect]:
        rects: List[Rect] = []
        for d in page.get_drawings():
            r = d.get("rect")
            if r is None:
                continue
            rects.append(_rect(r))
        return rects

    @staticmethod
    def _images(page) -> List[ImageRef]:
        out: List[ImageRef] = []
        for info in page.get_image_info(xrefs=True):
            out.append(
                ImageRef(
                    rect=_rect(info["bbox"]),
                    width_px=int(info.get("width", 0)),
                    height_px=int(info.get("height", 0)),
                    xref=int(info.get("xref", 0)),
                )
            )
        return out

    def _links(self, page) -> List[LinkRef]:
        out: List[LinkRef] = []
        for lk in page.get_links():
            rect = _rect(lk["from"])
            kind = lk.get("kind")
            if kind == pymupdf.LINK_URI and lk.get("uri"):
                out.append(LinkRef(rect=rect, uri=lk["uri"]))
            elif kind in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED):
                target = lk.get("page", -1)
                if target is None or target < 0:
                    # named destination: resolve the name to a page
                    name = lk.get("nameddest") or ""
                    target = self._named_pages().get(name, -1)
                if target is not None and target >= 0:
                    out.append(LinkRef(rect=rect, target_page=int(target)))
        return out

    def _named_pages(self) -> Dict[str, int]:
        if self._names is None:
            self._names = {
                name: int(info.get("page", -1))
                for name, info in self.doc.resolve_names().items()
            }
        return self._names

    @staticmethod
    def _notes(page) -> List[NoteRef]:
        out: List[NoteRef] = []
        annot = page.first_annot
        while annot is not None:
            kind = annot.type[1] if annot.type else ""
            content = (annot.info or {}).get("content", "") or ""
            if kind in _NOTE_TYPES and content.strip():
                out.append(NoteRef(rect=_rect(annot.rect), text=content.strip()))
            annot = annot.next
        return out

    @staticmethod
    def _tables(page, strategy: str) -> List[TableRef]:
        out: List[TableRef] = []
        finder = page.find_tables(strategy=strategy)
        for t in finder.tables:
            rows = [[(c or "").replace("\n", " ").strip() for c in row] for row in t.extract()]
            out.append(TableRef(rect=_rect(t.bbox), rows=rows))
        return out
