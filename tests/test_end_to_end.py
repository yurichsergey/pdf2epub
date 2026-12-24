"""End-to-end tests on a synthetic PDF, plus a check on the sample book when it is present."""

import hashlib
import re
import zipfile
from pathlib import Path

import pytest

from pdf2epub.convert import convert
from pdf2epub.profile import load_profile

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_BOOK = ROOT / "Learn Concurrent Programming with Go (James Cutajar) (Z-Library).pdf"


def _chapters(epub: zipfile.ZipFile):
    return {n: epub.read(n).decode("utf-8") for n in epub.namelist()
            if n.startswith("OEBPS/text/chapter-")}


def test_synthetic_book_round_trip(sample_pdf, tmp_path):
    out = tmp_path / "sample.epub"
    result = convert(str(sample_pdf), load_profile("generic"), str(out))
    qa = result.qa

    assert out.exists()
    assert qa["pages"] == 2
    assert qa["outline_entries"] == 2
    assert qa["counts"].get("code_blocks", 0) >= 1
    assert qa["counts"].get("figures_with_caption", 0) == 1
    assert qa["counts"].get("links_uri", 0) == 1
    assert qa["counts"].get("links_page", 0) == 1

    with zipfile.ZipFile(out) as z:
        assert z.namelist()[0] == "mimetype"
        assert z.read("mimetype") == b"application/epub+zip"
        chapters = _chapters(z)
        text = "\n".join(chapters.values())
        # headings from the outline and the body
        assert "<h1>" in text and "1 Introduction" in text
        # hyphen at the line end was rejoined
        assert "simply joined back together" in text
        # code kept as a code block with indentation
        assert '<pre class="code"><code>func main() {' in text
        assert "    for i := 0; i &lt; 3; i++ {" in text
        # the figure was saved and captioned
        assert "Figure 1.1 A test diagram" in text
        assert any(n.startswith("OEBPS/images/fig-") for n in z.namelist())
        # links: external and internal
        assert 'href="https://example.com/"' in text
        # the link on page 2 points back to page 1 (anchor pg1 in the first chapter)
        assert re.search(r'href="chapter-\d{3}\.xhtml#pg1"', text)
        # nav document and OPF present, NCX omitted
        assert "OEBPS/text/nav.xhtml" in z.namelist()
        assert "OEBPS/toc.ncx" not in z.namelist()
        opf = z.read("OEBPS/content.opf").decode("utf-8")
        assert "<dc:title>Synthetic Book</dc:title>" in opf
        assert "urn:uuid:" in opf
        assert 'dcterms:modified">2024-01-10T09:00:45Z' in opf


def test_conversion_is_deterministic(sample_pdf, tmp_path):
    a = tmp_path / "a.epub"
    b = tmp_path / "b.epub"
    convert(str(sample_pdf), load_profile("generic"), str(a))
    convert(str(sample_pdf), load_profile("generic"), str(b))
    assert hashlib.sha256(a.read_bytes()).hexdigest() == hashlib.sha256(b.read_bytes()).hexdigest()


def test_cli_inspect_and_profiles(sample_pdf, capsys):
    from pdf2epub.cli import main
    assert main(["inspect", str(sample_pdf), "--limit", "5"]) == 0
    assert "body size" in capsys.readouterr().out
    assert main(["profiles"]) == 0
    assert "generic" in capsys.readouterr().out


@pytest.mark.skipif(not SAMPLE_BOOK.exists(), reason="sample book is not in the repository")
def test_sample_book_counts(tmp_path):
    out = tmp_path / "go.epub"
    result = convert(str(SAMPLE_BOOK), load_profile("manning"), str(out))
    qa = result.qa
    c = qa["counts"]
    assert qa["pages"] == 329
    assert qa["chapters"] >= 15
    assert c.get("links_page", 0) > 2000          # about 2,900 link annotations in the PDF
    assert c.get("listings_with_caption", 0) >= 130   # 199 listing captions, some attach to split blocks
    assert c.get("figures_with_caption", 0) >= 120    # 143 figure captions
    assert qa["running_head_lines_dropped"] > 200
    with zipfile.ZipFile(out) as z:
        text = "\n".join(_chapters(z).values())
    # running heads such as "CHAPTER 2 Dealing with threads" are gone from the text
    assert not re.search(r"<p>CHAPTER \d+", text)
    assert "highthroughput" not in text   # kept with its hyphen by the profile
    # Listing 3.1: the arrow note sits above the line it points at, at the same indent
    assert re.search(r"    // Allocates memory space for an integer variable\n    count := 5", text)
    assert "Allocates memory space" not in re.sub(r"<pre.*?</pre>", "", text, flags=re.S)
    assert sum(qa["code_comments"].values()) > 500   # about 900 notes in the book


def test_raw_export_layout(sample_pdf, tmp_path):
    """--raw-dir writes every stage's data in one subfolder, and the sizes match the PDF."""
    import json
    raw = tmp_path / "raw"
    convert(str(sample_pdf), load_profile("generic"), str(tmp_path / "s.epub"), raw_dir=str(raw))
    for name in ("README.txt", "qa.json", "metadata.json", "outline.json", "links.json",
                 "annotations.json", "fonts/usage.json", "fonts/fonts.json", "images/images.json",
                 "figures/figures.json", "text/all.txt", "blocks/chapter-001.json"):
        assert (raw / name).exists(), name
    pages = sorted((raw / "pages").glob("page-*.json"))
    assert len(pages) == 2
    first = json.loads(pages[0].read_text(encoding="utf-8"))
    statuses = {ln["status"] for ln in first["lines"]}
    assert "flow" in statuses
    assert all("spans" in ln and "role" in ln for ln in first["lines"])
    assert len(list((raw / "text").glob("page-*.txt"))) == 2
    assert (raw / "fonts" / "files").is_dir()


def test_extract_command_writes_only_raw(sample_pdf, tmp_path, capsys):
    from pdf2epub.cli import main
    raw = tmp_path / "only-raw"
    assert main(["extract", str(sample_pdf), "--raw-dir", str(raw)]) == 0
    assert (raw / "README.txt").exists()
    assert not list(tmp_path.glob("*.epub"))
