"""Shared fixtures: a small synthetic PDF that exercises every pipeline stage."""

import sys
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def build_sample_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=500)
    # chapter heading (large bold)
    page.insert_text((40, 60), "1 Introduction", fontsize=18, fontname="hebo")
    # body paragraph with a hyphenated line break and a first-line indent
    body = [
        "    This paragraph wraps across several lines so that the",
        "reader sees one paragraph, with the sim-",
        "ply joined back together at the line end.",
    ]
    for i, text in enumerate(body):
        page.insert_text((40, 90 + i * 14), text, fontsize=10, fontname="tiro")
    # a code listing in monospace
    code = [
        "func main() {",
        "    for i := 0; i < 3; i++ {",
        "    }",
        "}",
    ]
    for i, text in enumerate(code):
        page.insert_text((60, 170 + i * 11), text, fontsize=8, fontname="cour")
    # a figure: a drawing with its caption below
    page.draw_rect(pymupdf.Rect(60, 230, 260, 300), color=(0, 0, 0), width=1)
    page.draw_line((80, 250), (240, 280), color=(0, 0, 0), width=1)
    page.insert_text((60, 315), "Figure 1.1 A test diagram", fontsize=9, fontname="helv")
    # a link: external URI on the word "Introduction"
    page.insert_link({
        "kind": pymupdf.LINK_URI,
        "from": pymupdf.Rect(40, 330, 140, 342),
        "uri": "https://example.com/",
    })
    page.insert_text((40, 340), "See the website", fontsize=10, fontname="tiro")
    # second page: continuation text and an internal link back to page 1
    page2 = doc.new_page(width=400, height=500)
    page2.insert_text((40, 60), "2 Second chapter", fontsize=18, fontname="hebo")
    page2.insert_text((40, 90), "Back to the introduction.", fontsize=10, fontname="tiro")
    page2.insert_link({
        "kind": pymupdf.LINK_GOTO,
        "from": pymupdf.Rect(40, 80, 200, 96),
        "page": 0,
    })
    doc.set_toc([[1, "1 Introduction", 1], [1, "2 Second chapter", 2]])
    doc.set_metadata({"title": "Synthetic Book", "author": "Test Author",
                      "modDate": "D:20240110130045+04'00'"})
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def sample_pdf(tmp_path_factory) -> Path:
    return build_sample_pdf(tmp_path_factory.mktemp("pdf") / "sample.pdf")
