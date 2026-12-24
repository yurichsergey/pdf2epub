"""Tests for the paragraph engine, sidebars, indentation, contents and the audit metric."""

import re

from pdf2epub.convert import build_toc, formatting_metrics
from pdf2epub.lines import merge_same_baseline
from pdf2epub.model import Line, OutlineItem, Rect, Span
from pdf2epub.profile import load_profile
from pdf2epub.structure import (
    AsideBlock, BlockBuilder, CalloutItem, CaptionBlock, CodeBlock, ContentsBlock, ListBlock,
    LineItem, OtherItem, ParaBlock, TocNode, _restore_indent, line_size, runs_from_line,
)


def span(text, x0, x1, y0=100.0, size=10.0, font="Body", mono=False):
    return Span(text=text, font=font, size=size, bold=False, italic=False, mono=mono,
                rect=Rect(x0, y0, x1, y0 + size))


def line(text, x0, x1, y0, size=10.0, mono=False, font="Body"):
    return Line(rect=Rect(x0, y0, x1, y0 + size), spans=[span(text, x0, x1, y0, size, font, mono)], page=0)


def builder():
    return BlockBuilder(indent_pt=6, line_break_factor=1.6, hyphenation=True,
                        is_callout_label=lambda t: False)


def item(ln, role="body", page=0, margin=100.0, right=400.0, code_left=0.0):
    return LineItem(line=ln, role=role, kind=None, page=page, margin=margin, right=right,
                    code_left=code_left)


def para_texts(blocks):
    return ["".join(r.text for r in b.runs) for b in blocks if isinstance(b, ParaBlock)]


# -- paragraph engine ---------------------------------------------------------
def test_justified_paragraph_ends_on_short_last_line():
    b = builder()
    b.feed(item(line("first full line of the paragraph that fills the column", 100, 400, 100.0)))
    b.feed(item(line("second full line of the paragraph that fills the column", 100, 400, 112.0)))
    b.feed(item(line("short end.", 100, 180, 124.0)))          # last line: stops well short
    b.feed(item(line("Next paragraph starts here", 100, 380, 140.0)))
    texts = para_texts(b.finish())
    assert len(texts) == 2
    assert texts[0].endswith("short end.")


def test_ragged_text_keeps_short_lines_together():
    b = builder()
    b.feed(item(line("For online information and ordering of this book,", 100, 300, 100.0)))
    b.feed(item(line("www.example.com for more details.", 100, 260, 112.0)))
    b.feed(item(line("Second part of the note.", 100, 230, 124.0)))
    assert len(para_texts(b.finish())) == 1


def test_lowercase_start_continues_paragraph_even_when_indented():
    b = builder()
    b.feed(item(line("A sentence that is interrupted", 100, 400, 100.0)))
    b.feed(item(line("by an indented step", 112, 300, 112.0)))   # would start a paragraph by indent alone
    texts = para_texts(b.finish())
    assert texts == ["A sentence that is interrupted by an indented step"]


def test_indented_capital_line_starts_new_paragraph():
    b = builder()
    b.feed(item(line("End of the first paragraph with a full line that fills the column well", 100, 400, 100.0)))
    b.feed(item(line("Start of the second paragraph", 112, 300, 112.0)))
    assert len(para_texts(b.finish())) == 2


def test_hyphen_at_line_end_is_rejoined():
    b = builder()
    b.feed(item(line("the sim-", 100, 200, 100.0)))
    b.feed(item(line("ply joined here", 100, 200, 112.0)))
    assert para_texts(b.finish()) == ["the simply joined here"]


def test_caption_wraps_to_the_next_line():
    b = builder()
    b.feed(LineItem(line=line("Figure 3.1 The title of a figure", 100, 300, 300.0, size=9.0),
                    role="caption", kind="figure", page=0, margin=100))
    b.feed(item(line("that wraps onto a second line.", 100, 280, 311.0, size=9.0)))
    blocks = b.finish()
    caps = [x for x in blocks if isinstance(x, CaptionBlock)]
    assert len(caps) == 1
    assert "second line" in "".join(r.text for r in caps[0].runs)
    assert not [x for x in blocks if isinstance(x, ParaBlock)]


def test_figure_does_not_end_an_open_paragraph():
    from pdf2epub.structure import FigureBlock
    b = builder()
    b.feed(item(line("A paragraph that is split by a picture and", 100, 400, 100.0)))
    b.feed(OtherItem(block=FigureBlock(image="x.png", caption=None, alt="x"), y0=110.0, page=0))
    b.feed(item(line("continues after it.", 100, 200, 124.0)))
    texts = para_texts(b.finish())
    assert texts == ["A paragraph that is split by a picture and continues after it."]


# -- sidebars ----------------------------------------------------------------
def test_continued_sidebar_joins_the_previous_sidebar():
    b = builder()
    first = CalloutItem(lines=[item(line("Heading inside the box", 110, 300, 470.0, font="H"))],
                        y0=463.0, page=0, kind="sidebar")
    b.feed(first)
    second = CalloutItem(lines=[item(line("Text carried over the page break.", 110, 300, 80.0), page=1)],
                         y0=54.0, page=1, kind="sidebar", continued=True)
    b.feed(second)
    blocks = b.finish()
    asides = [x for x in blocks if isinstance(x, AsideBlock)]
    assert len(asides) == 1 and asides[0].kind == "sidebar"
    assert len(asides[0].blocks) >= 2


# -- indentation of listings ---------------------------------------------------
def test_restore_indent_adds_missing_spaces_from_position():
    ln = line("doWork(i)", 131.5, 180, 100.0, size=8.0, mono=True)
    # Courier advance is 0.6 em: 38.4 pt offset at 8 pt is 8 characters
    assert _restore_indent("doWork(i)", ln, 8.0, code_left=93.1) == " " * 8 + "doWork(i)"


def test_restore_indent_keeps_text_already_indented():
    ln = line("    x", 93.1, 120, 100.0, size=8.0, mono=True)
    assert _restore_indent("    x", ln, 8.0, code_left=93.1) == "    x"


def test_code_block_keeps_restored_indent_through_builder():
    b = builder()
    a = line("for {", 93.1, 150, 100.0, size=8.0, mono=True)
    c = line("doWork(i)", 131.5, 180, 110.0, size=8.0, mono=True)
    for ln in (a, c):
        b.feed(item(ln, role="code", margin=102, code_left=93.1))
    blocks = b.finish()
    code = [x for x in blocks if isinstance(x, CodeBlock)][0]
    assert code.lines[1] == " " * 8 + "doWork(i)"


# -- column separation --------------------------------------------------------
def test_code_and_its_annotation_on_one_baseline_stay_apart():
    code = line("func main() {", 102, 190, 200.0, size=8.0, mono=True)
    note = line("Starts a new goroutine", 260, 380, 200.0, size=9.0, font="Label")
    merged = merge_same_baseline([code, note])
    assert len(merged) == 2


def test_caption_fragments_on_one_baseline_still_merge():
    a = line("Listing 2.1", 105, 148, 56.3, size=9.0)
    b = line("Function simulating some work", 157, 330, 56.3, size=9.0)
    merged = merge_same_baseline([a, b])
    assert len(merged) == 1
    assert merged[0].text == "Listing 2.1 Function simulating some work"


# -- contents -------------------------------------------------------------------
def _outline():
    return [
        OutlineItem(level=1, title="Part 1", page=2, has_children=True),
        OutlineItem(level=2, title="Chapter 1", page=3, has_children=True),
        OutlineItem(level=3, title="1.1 Section", page=4, has_children=False),
        OutlineItem(level=1, title="contents", page=7, has_children=False),
    ]


def test_build_toc_nests_by_level_and_respects_depth():
    tree = build_toc(_outline(), depth=2)
    assert [n.title for n in tree] == ["Part 1", "contents"]
    assert [c.title for c in tree[0].children] == ["Chapter 1"]
    assert tree[0].children[0].children == []          # level 3 is beyond depth 2
    full = build_toc(_outline(), depth=4)
    assert full[0].children[0].children[0].title == "1.1 Section"


def test_build_toc_skips_contents_pages_themselves():
    import re as _re
    tree = build_toc(_outline(), depth=4, skip=[_re.compile(r"^contents$")])
    assert all(n.title != "contents" for n in tree)


def test_generated_contents_block_renders_links():
    from pdf2epub.epub.xhtml import render_block
    nodes = [TocNode(title="Chapter 1", page=3, children=[TocNode(title="1.1", page=4)])]
    html_out = render_block(ContentsBlock(nodes), lambda t: f"chapter-001.xhtml#pg{t[1] + 1}")
    assert '<nav class="contents">' in html_out
    assert 'href="chapter-001.xhtml#pg4"' in html_out
    assert "epub:type" not in html_out


# -- profile options -------------------------------------------------------------
def test_roman_page_numbers_match_the_page_number_rule():
    prof = load_profile("generic")
    for text in ("v", "xii", "XIV", "42"):
        assert prof.page_number_re.search(text), text
    assert not prof.page_number_re.search("Learn")


def test_manning_profile_has_chapter_opener_and_contents_rules():
    prof = load_profile("manning")
    assert prof.opener_min_size == 24
    assert prof.opener_skip_art is True
    assert any(rx.search("brief contents") for rx in prof.generated_contents)


# -- formatting audit ------------------------------------------------------------
def test_formatting_metrics_counts_defects():
    paras = ["A proper paragraph that ends with a full stop.", "lowercase fragment", "x", "ends-"]
    m = formatting_metrics(paras, "A proper paragraph that ends with a full stop", "A proper paragraph")
    assert m["lowercase_start"] == 3   # "lowercase fragment", "x", "ends-"
    assert m["one_or_two_chars"] == 1
    assert m["ending_in_hyphen"] == 1
    assert m["word_recall"] == 1.0


def test_line_size_uses_characters_not_first_span():
    ln = Line(rect=Rect(0, 0, 100, 10), spans=[span("x", 0, 5, size=8.1, mono=True),
                                              span("the rest of a sentence here", 5, 100, size=9.96)],
              page=0)
    assert line_size(ln) == 9.96


# -- step numbers, code wrapping, pictures over text -----------------------------
def test_step_numbers_become_an_ordered_list():
    from pdf2epub.epub.xhtml import render_block
    from pdf2epub.structure import ParaBlock, Run
    runs = [Run("Intro text. "), Run("1", marker=True), Run(" A user submits the job. "),
            Run("2", marker=True), Run(" The OS places the job in a queue.")]
    html_out = render_block(ParaBlock(runs, kind="p"), lambda t: None)
    assert html_out.startswith("<p>Intro text.</p>")
    assert '<ol><li value="1">A user submits the job.</li><li value="2">The OS places the job in a queue.</li></ol>' in html_out


def test_small_digits_are_step_markers_only_in_body_lines():
    small = Span(text="2", font="FranklinGothic-Demi", size=6.96, bold=True, italic=False, mono=False,
                 rect=Rect(200, 100, 206, 107))
    text = Span(text="The operating system", font="Body", size=9.96, bold=False, italic=False, mono=False,
                rect=Rect(206, 100, 300, 110))
    ln = Line(rect=Rect(200, 100, 300, 110), spans=[small, text], page=0)
    body_runs = runs_from_line(ln, [], steps=True)
    assert body_runs[0].marker is True
    plain_runs = runs_from_line(ln, [], steps=False)
    assert not any(r.marker for r in plain_runs)


def test_code_css_wraps_instead_of_clipping():
    from pdf2epub.epub.writer import CSS
    block = CSS[CSS.index("pre.code"):CSS.index("pre.code") + 400]
    assert "white-space: pre-wrap" in block
    assert "overflow-wrap: anywhere" in block


def test_picture_covering_code_is_detected():
    from pdf2epub.figures import _covers_text
    code = Line(rect=Rect(102, 438, 356, 448), spans=[span("fmt.Println(x)", 102, 356, 438, 8.0, mono=True)], page=0)
    picture = Rect(282, 390, 482, 466)
    assert _covers_text(picture, [code], ["code"])
    assert not _covers_text(Rect(400, 100, 480, 150), [code], ["code"])
