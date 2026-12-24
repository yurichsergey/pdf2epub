"""Raw export: everything the converter read, in a plain folder, for inspection.

Written only when asked (``convert --raw-dir`` or ``extract``). Layout::

    <raw-dir>/
      README.txt                     what each file is
      qa.json                        the QA report of the same run
      metadata.json  outline.json  links.json  annotations.json
      text/     page-0001.txt ...  all.txt          plain text per page, reading order
      pages/    page-0001.json ...                 every line: spans, font, size, box, role, status
      fonts/    usage.json                         every font/size: characters, roles
                fonts.json                         embedded font programs and the pages they appear on
                files/                             the embedded font files themselves
      images/   images.json                        every embedded image object and where it appears
                native/                            the images exactly as stored in the PDF
      figures/  figures.json  *.png                the regions rendered into the EPUB
      blocks/   chapter-001.json ...               the structured blocks before XHTML

Backend methods used when present (optional in the protocol):
  embedded_fonts()        list of dicts: xref, name, type, ext, embedded, pages, bytes
  native_images(index)    list of dicts: xref, ext, bytes, width, height, colorspace, error
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional

from .model import RawPage


def _dump(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=False)
        fh.write("\n")


def _rect(r) -> List[float]:
    return [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]


def _line_record(index: int, line, role: str, kind: Optional[str], status: str) -> Dict:
    return {
        "index": index,
        "text": line.text,
        "role": role,
        "caption_kind": kind,
        "status": status,
        "bbox": _rect(line.rect),
        "spans": [
            {
                "text": s.text,
                "font": s.font,
                "size": s.size,
                "bold": s.bold,
                "italic": s.italic,
                "mono": s.mono,
                "bbox": _rect(s.rect),
            }
            for s in line.spans
        ],
    }


def write_raw(
    raw_dir: str,
    *,
    backend,
    pdf_path: str,
    raws: List[RawPage],
    roles: List[List[str]],
    kinds: List[List[Optional[str]]],
    status: List[List[str]],
    figures: List[Dict],
    chapters: List[Dict],
    images: Dict[str, bytes],
    outline,
    qa: Dict,
) -> None:
    root = Path(raw_dir)
    root.mkdir(parents=True, exist_ok=True)
    notes: List[str] = []

    # -- metadata, outline, links, annotations -----------------------------
    _dump(root / "metadata.json", {
        "input": Path(pdf_path).name,
        "input_sha256": qa.get("input_sha256"),
        "pages": len(raws),
        "backend": backend.name,
        "pdf_metadata": backend.metadata(),
        "body_font_size": qa.get("body_font_size"),
    })
    _dump(root / "outline.json", [
        {"level": o.level, "title": o.title, "page": o.page + 1 if o.page >= 0 else None,
         "has_children": o.has_children}
        for o in outline
    ])
    _dump(root / "links.json", [
        {"page": raw.index + 1, "links": [
            {"rect": _rect(lk.rect), "uri": lk.uri,
             "target_page": lk.target_page + 1 if lk.target_page is not None else None}
            for lk in raw.links]}
        for raw in raws if raw.links
    ])
    _dump(root / "annotations.json", [
        {"page": raw.index + 1, "rect": _rect(n.rect), "text": n.text}
        for raw in raws for n in raw.notes
    ])

    # -- text ----------------------------------------------------------------
    text_dir = root / "text"
    text_dir.mkdir(parents=True, exist_ok=True)
    all_parts: List[str] = []
    for raw in raws:
        page_lines = [ln.text for ln, st in zip(raw.lines, status[raw.index]) if st != "dropped:running-head"]
        body = "\n".join(page_lines)
        (text_dir / f"page-{raw.index + 1:04d}.txt").write_text(body + "\n", encoding="utf-8")
        all_parts.append(f"=== page {raw.index + 1} ===\n{body}")
    (text_dir / "all.txt").write_text("\n\n".join(all_parts) + "\n", encoding="utf-8")

    # -- pages: every line with its spans, role and what happened to it -----
    pages_dir = root / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    for raw in raws:
        p = raw.index
        record = {
            "page": p + 1,
            "width": raw.width,
            "height": raw.height,
            "drawings": len(raw.drawings),
            "images": [{"bbox": _rect(im.rect), "width_px": im.width_px,
                        "height_px": im.height_px, "xref": im.xref} for im in raw.images],
            "tables_detected": len(raw.tables),
            "lines": [
                _line_record(i, ln, roles[p][i], kinds[p][i], status[p][i])
                for i, ln in enumerate(raw.lines)
            ],
        }
        _dump(pages_dir / f"page-{p + 1:04d}.json", record)

    # -- fonts ----------------------------------------------------------------
    fonts_dir = root / "fonts"
    usage: Dict[str, Dict] = {}
    for raw in raws:
        for i, ln in enumerate(raw.lines):
            for s in ln.spans:
                key = f"{s.font} @ {s.size}"
                entry = usage.setdefault(key, {"font": s.font, "size": s.size, "chars": 0,
                                               "roles": Counter(), "mono": s.mono, "bold": s.bold,
                                               "italic": s.italic})
                n = len(s.text)
                entry["chars"] += n
                entry["roles"][roles[raw.index][i]] += n
    usage_list = []
    for key, e in sorted(usage.items(), key=lambda kv: -kv[1]["chars"]):
        usage_list.append({"font": e["font"], "size": e["size"], "characters": e["chars"],
                           "roles": dict(e["roles"].most_common()), "monospace": e["mono"],
                           "bold": e["bold"], "italic": e["italic"]})
    _dump(fonts_dir / "usage.json", usage_list)

    if hasattr(backend, "embedded_fonts"):
        font_files = fonts_dir / "files"
        font_files.mkdir(parents=True, exist_ok=True)
        listing = []
        for f in backend.embedded_fonts():
            entry = {k: v for k, v in f.items() if k != "bytes"}
            if f.get("bytes"):
                fname = f"{f['xref']:06d}-{Path(str(f['name'])).name or 'font'}.{f.get('ext') or 'bin'}"
                (font_files / fname).write_bytes(f["bytes"])
                entry["file"] = f"files/{fname}"
            listing.append(entry)
        _dump(fonts_dir / "fonts.json", listing)
    else:
        notes.append("fonts/files: this backend does not export embedded fonts (method embedded_fonts missing)")

    # -- images ---------------------------------------------------------------
    images_dir = root / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    if hasattr(backend, "native_images"):
        native = images_dir / "native"
        native.mkdir(parents=True, exist_ok=True)
        seen: Dict[int, Dict] = {}
        placements: Dict[int, List[int]] = defaultdict(list)
        for raw in raws:
            for img in backend.native_images(raw.index):
                xref = img["xref"]
                placements[xref].append(raw.index + 1)
                if xref in seen:
                    continue
                if img.get("bytes"):
                    fname = f"x{xref:06d}.{img.get('ext') or 'bin'}"
                    (native / fname).write_bytes(img["bytes"])
                    seen[xref] = {"file": f"native/{fname}"}
                else:
                    seen[xref] = {"error": img.get("error", "no data")}
                seen[xref].update({
                    "xref": xref, "width": img.get("width"), "height": img.get("height"),
                    "colorspace": img.get("colorspace"), "ext": img.get("ext"),
                    "bytes": len(img.get("bytes") or b""),
                })
        for xref, info in seen.items():
            info["pages"] = placements[xref]
        _dump(images_dir / "images.json", sorted(seen.values(), key=lambda d: d["xref"]))
    else:
        notes.append("images/native: this backend does not export native images (method native_images missing)")

    # -- figures and blocks -----------------------------------------------------
    fig_dir = root / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    for name, data in images.items():
        if name.startswith("fig-") or name == "cover.png":
            (fig_dir / name).write_bytes(data)
    _dump(fig_dir / "figures.json", figures)

    blocks_dir = root / "blocks"
    for ch in chapters:
        stem = Path(ch["file"]).stem
        _dump(blocks_dir / f"{stem}.json", {
            "file": ch["file"],
            "title": ch["title"],
            "start_page": ch["start_page"] + 1,
            "blocks": [_to_plain(b) for b in ch["blocks"]],
        })

    _dump(root / "qa.json", qa)

    readme = _readme(qa, backend, notes)
    (root / "README.txt").write_text(readme, encoding="utf-8")


def _to_plain(obj):
    """Dataclasses, lists, tuples -> JSON-friendly values."""
    if dataclasses.is_dataclass(obj):
        return {k: _to_plain(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    return obj


def _readme(qa: Dict, backend, notes: List[str]) -> str:
    lines = [
        "pdf2epub raw export",
        "===================",
        "",
        f"Input:    {qa.get('input')}",
        f"Pages:    {qa.get('pages')}",
        f"Profile:  {qa.get('profile')}",
        f"Backend:  {backend.name}",
        "",
        "Files",
        "-----",
        "metadata.json      PDF metadata and the pipeline's body font size",
        "outline.json       bookmarks (level, title, page); used for chapter splits",
        "links.json         link annotations per page (URI or target page)",
        "annotations.json   PDF text annotations (notes) per page",
        "qa.json            the QA report of this run (counts, formatting audit, warnings)",
        "",
        "text/page-NNNN.txt plain text of each page in reading order (running heads removed)",
        "text/all.txt       all pages in one file, with page markers",
        "",
        "pages/page-NNNN.json  every text line on the page:",
        "                      text, role (body, h1-h3, code, caption, figure_text, ignore),",
        "                      caption_kind, status (what happened to the line), box,",
        "                      and every span with font, size, bold, italic, monospace, box.",
        "                      status values: flow (became text), dropped:running-head,",
        "                      cover, consumed:figure, consumed:table, consumed:callout,",
        "                      consumed:sidebar, annotation, code-comment (a note written",
        "                      into a listing as a comment, above the line it points at).",
        "",
        "fonts/usage.json   every font and size in the PDF: characters, and the roles they got",
        "fonts/fonts.json   embedded font programs with the pages they are used on",
        "fonts/files/       the embedded font files, as stored in the PDF",
        "",
        "images/images.json every image object: xref, size, colour space, pages it appears on",
        "images/native/     the images exactly as stored in the PDF (no re-encoding)",
        "",
        "figures/figures.json  figure regions rendered into the EPUB (page, box, caption)",
        "figures/*.png         the rendered figure images",
        "",
        "blocks/chapter-NNN.json  the structured blocks of each chapter before XHTML:",
        "                         paragraphs, headings, code, lists, figures, sidebars, contents.",
        "",
    ]
    if notes:
        lines.append("Not exported by this backend:")
        lines.extend(f"  - {n}" for n in notes)
        lines.append("")
    return "\n".join(lines)
