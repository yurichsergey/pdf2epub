"""Unit tests for the stages that do not need a real PDF."""

import re

import pytest

from pdf2epub.lines import merge_same_baseline
from pdf2epub.model import Line, Rect, Span
from pdf2epub.profile import ProfileError, load_profile
from pdf2epub.structure import (
    BlockBuilder, CodeBlock, HeadingBlock, LineItem, ParaBlock, Run,
    append_runs, collect_compounds, runs_from_line,
)
from pdf2epub.tables import normalise_rows
from pdf2epub.model import TableRef


def span(text, x0, x1, y0=100.0, size=10.0, font="Body", mono=False, bold=False):
    return Span(text=text, font=font, size=size, bold=bold, italic=False, mono=mono,
                rect=Rect(x0, y0, x1, y0 + size))


def line(spans, page=0, y0=100.0, size=10.0):
    x0 = min(s.rect.x0 for s in spans)
    x1 = max(s.rect.x1 for s in spans)
    return Line(rect=Rect(x0, y0, x1, y0 + size), spans=spans, page=page)


# -- profiles ----------------------------------------------------------------
def test_generic_profile_loads():
    p = load_profile("generic")
    assert p.name == "generic"
    assert p.fallback == "auto"
    assert p.figure_re is not None


def test_manning_extends_generic_and_keeps_its_rules_first():
    p = load_profile("manning")
    assert p.name == "manning"
    assert p.font_rules[0].role == "h1"          # child rules come first
    assert p.figure_re.search("Figure 1.2 Something")
    assert "high-throughput" in p.hyphen_keep


def test_profile_rejects_unknown_role(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("fonts:\n  - {match: 'X', role: nonsense}\n", encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile(str(bad))


def test_profile_rejects_extends_cycle(tmp_path):
    a = tmp_path / "a.yaml"
    b = tmp_path / "b.yaml"
    a.write_text("extends: b.yaml\n", encoding="utf-8")
    b.write_text("extends: a.yaml\n", encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile(str(a))


def test_profile_without_publisher_is_a_valid_profile(tmp_path):
    p = tmp_path / "custom.yaml"
    p.write_text("name: custom\nfallback: body\n", encoding="utf-8")
    prof = load_profile(str(p))
    assert prof.name == "custom"
    assert prof.fallback == "body"
    assert prof.font_rules == []


# -- text helpers ------------------------------------------------------------
def test_line_text_inserts_space_only_for_real_gaps():
    tight = line([span("Listing", 100, 140), span("2.1", 140.2, 160)])
    gapped = line([span("Listing", 100, 140), span("Function", 150, 200)])
    assert tight.text == "Listing2.1"
    assert gapped.text == "Listing Function"


def test_code_lines_keep_raw_text():
    gapped = line([span("x", 100, 105, mono=True), span("y", 120, 125, mono=True)])
    assert gapped.raw_text == "xy"


def test_merge_same_baseline_joins_fragments():
    a = line([span("NOTE", 105, 126)], y0=200.0)
    b = line([span("Visit the site", 134, 220)], y0=200.3)
    merged = merge_same_baseline([a, b])
    assert len(merged) == 1
    assert merged[0].text == "NOTE Visit the site"


def test_merge_keeps_separate_lines_apart():
    a = line([span("first", 100, 140)], y0=100.0)
    b = line([span("second", 100, 150)], y0=114.0)
    assert len(merge_same_baseline([a, b])) == 2


def test_hyphen_joins_split_word():
    target = [Run("sim-")]
    append_runs(target, [Run("ply joined")], hyphenation=True)
    assert "".join(r.text for r in target) == "simply joined"


def test_hyphen_kept_for_known_compound():
    target = [Run("a high-")]
    append_runs(target, [Run("throughput system")], hyphenation=True,
                compounds={"high-throughput"})
    assert "".join(r.text for r in target) == "a high-throughput system"


def test_collect_compounds_ignores_line_end_hyphens():
    found = collect_compounds(["a high-throughput service", "time-", "sharing"])
    assert found == {"high-throughput"}


# -- structure ----------------------------------------------------------------
def test_paragraph_breaks_on_indent_and_gap():
    builder = BlockBuilder(indent_pt=6, line_break_factor=1.6,
                           hyphenation=True, is_callout_label=lambda t: False)
    margin = 100.0
    first = line([span("First paragraph line", 112, 300)], y0=100.0)
    second = line([span("second line of it", 100, 300)], y0=112.0)
    third = line([span("New paragraph", 112, 300)], y0=124.0)  # indented: new paragraph
    for ln in (first, second, third):
        builder.feed(LineItem(line=ln, role="body", kind=None, page=0, margin=margin))
    blocks = builder.finish()
    paras = [b for b in blocks if isinstance(b, ParaBlock)]
    assert len(paras) == 2
    assert "".join(r.text for r in paras[0].runs) == "First paragraph line second line of it"


def test_code_lines_form_one_block_and_keep_blank_lines():
    builder = BlockBuilder(indent_pt=6, line_break_factor=1.6,
                           hyphenation=True, is_callout_label=lambda t: False)
    a = line([span("package main", 93, 180, y0=100.0, size=8, mono=True)], y0=100.0, size=8)
    b = line([span("import (", 93, 150, y0=120.0, size=8, mono=True)], y0=120.0, size=8)
    for ln in (a, b):
        builder.feed(LineItem(line=ln, role="code", kind=None, page=0, margin=93))
    blocks = builder.finish()
    codes = [x for x in blocks if isinstance(x, CodeBlock)]
    assert len(codes) == 1
    assert codes[0].lines == ["package main", "", "import ("]


def test_heading_runs_are_plain():
    ln = line([span("Introduction", 40, 120, size=18, bold=True)], size=18)
    runs = runs_from_line(ln, [], plain=True)
    assert runs[0].strong is False


# -- tables ---------------------------------------------------------------------
def test_table_needs_two_rows_and_text():
    assert normalise_rows(TableRef(Rect(0, 0, 1, 1), [["a", "b"]])) is None
    assert normalise_rows(TableRef(Rect(0, 0, 1, 1), [["", ""], ["", ""]])) is None
    rows = normalise_rows(TableRef(Rect(0, 0, 1, 1), [["h1", "h2"], ["x", "y"]]))
    assert rows == [["h1", "h2"], ["x", "y"]]


def test_short_rows_are_padded():
    rows = normalise_rows(TableRef(Rect(0, 0, 1, 1), [["a", "b", "c"], ["d"]]))
    assert rows[1] == ["d", "", ""]
