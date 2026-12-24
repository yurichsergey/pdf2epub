"""EPUB 3 packaging with a deterministic zip.

Determinism: entries have a fixed timestamp and order, the book identifier
is a UUID derived from the PDF's hash, and the modified date comes from the
PDF itself (never from the clock).
"""

from __future__ import annotations

import uuid
import zipfile
from dataclasses import dataclass, field
from html import escape
from typing import Dict, List, Optional

FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
NAMESPACE = uuid.NAMESPACE_URL

CSS = """\
/* Reader-friendly defaults. All sizes are relative, so the reader's font size
   setting scales the whole book, including code blocks. */
html { font-size: 100%; }
body { font-family: serif; line-height: 1.45; margin: 0.4em 0.6em; }
body.cover { margin: 0; text-align: center; }
body.cover img { max-width: 100%; max-height: 100%; height: auto; }
h1 { font-size: 1.7em; margin: 1.2em 0 0.6em; }
h2 { font-size: 1.35em; margin: 1.1em 0 0.5em; }
h3 { font-size: 1.15em; margin: 1em 0 0.4em; }
p { margin: 0 0 0.6em 0; text-indent: 1.2em; text-align: left; }
p.aside-p, aside.pdf-note p { text-indent: 0; }
p.caption { font-family: sans-serif; font-size: 0.85em; margin: 0.8em 0 0.3em; text-indent: 0; }
p.caption-listing { font-weight: bold; }
/* Code never disappears off the edge: long lines wrap instead of being clipped, and
   indentation is kept. Readers that cannot scroll a block still show every character. */
pre.code { font-family: monospace; font-size: 0.85em; line-height: 1.3; white-space: pre-wrap;
           overflow-wrap: anywhere; max-width: 100%; background: #f4f4f4; padding: 0.5em 0.7em;
           margin: 0.6em 0; border-radius: 3px; }
ol { margin: 0.4em 0 0.8em 1.6em; padding: 0; }
ol li { margin-bottom: 0.4em; text-indent: 0; }
code { font-family: monospace; font-size: 0.9em; }
figure { margin: 1em 0; text-align: center; }
figure img { max-width: 100%; height: auto; }
figcaption { font-family: sans-serif; font-size: 0.85em; margin-top: 0.4em; }
aside.callout { border-left: 3px solid #888; padding: 0.2em 0.9em; margin: 1em 0; }
aside.pdf-note { border: 1px dashed #999; padding: 0.2em 0.7em; margin: 0.8em 0; font-size: 0.9em; }
ul { margin: 0.4em 0 0.8em 1.2em; padding: 0; }
li { margin-bottom: 0.3em; }
table.pdf-table { border-collapse: collapse; margin: 0.8em auto; max-width: 100%; font-size: 0.9em; }
nav.contents ul { list-style: none; margin: 0.2em 0 0.2em 1em; padding: 0; }
nav.contents > ul { margin-left: 0; }
nav.contents li { margin: 0.25em 0; text-indent: 0; }
nav.contents a { text-decoration: none; }
p.annotation { font-family: sans-serif; font-size: 0.85em; text-indent: 0; color: #333; margin: 0.2em 0 0.5em 1.2em; }
aside.sidebar { background: #f3f5f7; border: 1px solid #c9d1d9; border-radius: 4px; padding: 0.3em 0.9em; margin: 1em 0; }
aside.sidebar h3 { margin-top: 0.4em; }
table.pdf-table caption { font-family: sans-serif; font-size: 0.85em; margin-bottom: 0.3em; }
table.pdf-table th, table.pdf-table td { border: 1px solid #999; padding: 0.2em 0.4em; vertical-align: top; }
"""


@dataclass
class NavNode:
    title: str
    href: Optional[str]
    children: List["NavNode"] = field(default_factory=list)


@dataclass
class Chapter:
    file_name: str            # e.g. text/chapter-001.xhtml
    title: str
    xhtml: str


@dataclass
class Book:
    title: str
    author: str
    language: str
    source_sha256: str
    modified: str             # ISO 8601, UTC, from the PDF
    chapters: List[Chapter]
    nav: List[NavNode]
    images: Dict[str, bytes]  # file name (in images/) -> bytes
    cover_image: Optional[str] = None   # file name in images/
    cover_xhtml: Optional[str] = None


def _e(text: str) -> str:
    return escape(text, quote=True)


def _nav_href(href: Optional[str]) -> Optional[str]:
    """Hrefs are stored relative to OEBPS/. nav.xhtml lives in OEBPS/text/."""
    if href and href.startswith("text/"):
        return href[len("text/"):]
    return href


def _nav_items(nodes: List[NavNode], indent: int = 0) -> str:
    pad = "  " * indent
    out = []
    for n in nodes:
        title = _e(n.title or "")
        href = _nav_href(n.href)
        link = f'<a href="{_e(href)}">{title}</a>' if href else f"<span>{title}</span>"
        if n.children:
            out.append(f"{pad}<li>{link}\n{pad} <ol>\n{_nav_items(n.children, indent + 2)}{pad} </ol>\n{pad}</li>\n")
        else:
            out.append(f"{pad}<li>{link}</li>\n")
    return "".join(out)


def _nav_xhtml(book: Book) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
        f' xml:lang="{_e(book.language)}" lang="{_e(book.language)}">\n'
        "<head><meta charset=\"utf-8\"/><title>Contents</title>"
        '<link rel="stylesheet" type="text/css" href="../styles.css"/></head>\n'
        "<body>\n"
        '<nav epub:type="toc" id="toc">\n<h1>Contents</h1>\n<ol>\n'
        f"{_nav_items(book.nav)}"
        "</ol>\n</nav>\n"
        "</body>\n</html>\n"
    )


def book_identifier(source_sha256: str) -> str:
    return "urn:uuid:" + str(uuid.uuid5(NAMESPACE, "urn:sha256:" + source_sha256))


def _opf(book: Book, identifier: str) -> str:
    manifest = [
        '<item id="nav" href="text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="styles.css" media-type="text/css"/>',
    ]
    spine = []
    if book.cover_xhtml:
        manifest.append('<item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="cover" linear="yes"/>')
    for i, ch in enumerate(book.chapters, start=1):
        manifest.append(
            f'<item id="ch{i:03d}" href="{_e(ch.file_name)}" media-type="application/xhtml+xml"/>'
        )
        spine.append(f'<itemref idref="ch{i:03d}"/>')
    for j, name in enumerate(sorted(book.images), start=1):
        props = ' properties="cover-image"' if name == book.cover_image else ""
        manifest.append(
            f'<item id="img{j:04d}" href="images/{_e(name)}" media-type="image/png"{props}/>'
        )
    meta_cover = ""
    if book.cover_image:
        meta_cover = '<meta name="cover" content="cover-image"/>'
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"'
        f' unique-identifier="bookid" xml:lang="{_e(book.language)}">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">{_e(identifier)}</dc:identifier>\n'
        f"    <dc:title>{_e(book.title)}</dc:title>\n"
        f"    <dc:creator>{_e(book.author)}</dc:creator>\n"
        f"    <dc:language>{_e(book.language)}</dc:language>\n"
        f'    <meta property="dcterms:modified">{_e(book.modified)}</meta>\n'
        f"    {meta_cover}\n"
        "  </metadata>\n"
        "  <manifest>\n    " + "\n    ".join(manifest) + "\n  </manifest>\n"
        '  <spine>\n    ' + "\n    ".join(spine) + "\n  </spine>\n"
        "</package>\n"
    )


def _zip_entry(zf: zipfile.ZipFile, name: str, data: bytes, compress: bool) -> None:
    info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_TIME)
    info.external_attr = 0o644 << 16
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    zf.writestr(info, data)


def write_epub(path: str, book: Book) -> str:
    """Write the EPUB and return its identifier."""
    identifier = book_identifier(book.source_sha256)
    entries: List[tuple] = []
    entries.append(("META-INF/container.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>\n'
        "</container>\n"
    ).encode("utf-8")))
    entries.append(("OEBPS/content.opf", _opf(book, identifier).encode("utf-8")))
    entries.append(("OEBPS/text/nav.xhtml", _nav_xhtml(book).encode("utf-8")))
    entries.append(("OEBPS/styles.css", CSS.encode("utf-8")))
    if book.cover_xhtml:
        entries.append(("OEBPS/text/cover.xhtml", book.cover_xhtml.encode("utf-8")))
    for ch in book.chapters:
        entries.append((f"OEBPS/{ch.file_name}", ch.xhtml.encode("utf-8")))
    for name in sorted(book.images):
        entries.append((f"OEBPS/images/{name}", book.images[name]))

    with zipfile.ZipFile(path, "w") as zf:
        # The mimetype entry must come first and must not be compressed.
        _zip_entry(zf, "mimetype", b"application/epub+zip", compress=False)
        for name, data in entries:
            _zip_entry(zf, name, data, compress=True)
    return identifier
