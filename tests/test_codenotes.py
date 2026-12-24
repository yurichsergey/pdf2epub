"""Listing annotations written as code comments: connectors, targets and wrapping."""

from pdf2epub import codenotes as cn
from pdf2epub.figures import _beside_code
from pdf2epub.model import Line, Rect, Span


def R(x0, y0, x1, y1):
    return Rect(x0, y0, x1, y1)


def code_row(idx, x0, y0, x1, y1):
    return (idx, R(x0, y0, x1, y1))


# A note with one arrow: head, horizontal leader and the bar that runs along the text.
ARROW = [R(189.4, 584.1, 194.0, 588.3), R(194.0, 586.0, 214.3, 586.3), R(214.0, 550.0, 214.3, 586.2)]
# A bracket with no arrow: one vertical rule.
BRACKET = [R(309.8, 54.4, 310.0, 82.3)]
CODE = [
    code_row(0, 93, 570, 155, 579),    # func main() {
    code_row(1, 93, 581, 175, 589),    # count := 5
    code_row(2, 93, 591, 227, 599),    # go countdown(&count)
]


# -- connectors ---------------------------------------------------------------
def test_arrow_parts_form_one_connector_with_its_head():
    conns = cn.connectors(ARROW)
    assert len(conns) == 1
    assert len(conns[0].heads) == 1
    assert conns[0].rule is not None


def test_a_lone_horizontal_rule_is_not_a_connector():
    assert cn.connectors([R(10, 100, 200, 100.3)]) == []


def test_bracket_rule_is_a_connector_without_heads():
    conns = cn.connectors(BRACKET)
    assert len(conns) == 1 and conns[0].heads == ()


def test_crossing_leader_does_not_join_another_note():
    # note A: its own head, leader and bar
    note_a = [R(258.8, 242.8, 263.3, 247.0), R(263.3, 244.8, 327.5, 245.1), R(327.3, 244.9, 327.5, 303.4)]
    # note B: a bar at x=315 that another note's leader crosses at y=333
    bar_b = R(314.8, 265.0, 315.1, 376.3)
    crossing_leader = R(263.3, 333.0, 327.5, 333.2)
    conns = cn.connectors(note_a + [bar_b, crossing_leader])
    bar_only = [c for c in conns if c.rule == bar_b]
    assert len(bar_only) == 1 and bar_only[0].heads == ()


def test_parts_that_end_on_each_other_join_across_a_shared_bar():
    # two arrows share one bar: the bar is the join point of both
    head_top = R(258.8, 242.8, 263.3, 247.0)
    leader_top = R(263.3, 244.8, 327.5, 245.1)
    bar = R(327.3, 244.9, 327.5, 303.4)
    head_low = R(258.8, 331.0, 263.3, 335.2)
    leader_low = R(263.3, 333.0, 327.5, 333.2)
    bar_low = R(327.3, 287.7, 327.5, 333.1)
    conns = cn.connectors([head_top, leader_top, bar, head_low, leader_low, bar_low])
    assert len(conns) == 1
    assert len(conns[0].heads) == 2


# -- finding the code line ---------------------------------------------------
def test_arrow_points_to_the_code_row_under_its_head():
    conns = cn.connectors(ARROW)
    # the head sits at y 586 -> `count := 5`
    assert cn.find_target(R(219, 550, 306, 568), conns[0], CODE) == (1, "arrow")


def test_two_arrows_on_one_note_use_the_first_target():
    heads = [R(258.8, 242.8, 263.3, 247.0), R(258.8, 331.0, 263.3, 335.2)]
    rows = [code_row(0, 131, 240, 208, 248), code_row(1, 131, 330, 208, 338)]
    conn = cn.connectors(heads + [R(263.3, 244.8, 327.5, 245.1), R(327.3, 244.9, 327.5, 333.0)])[0]
    assert cn.find_target(R(333, 276, 393, 304), conn, rows) == (0, "arrow")


def test_bracket_points_to_the_first_code_line_it_spans():
    conn = cn.connectors([R(309.8, 572.0, 310.0, 586.0)])[0]   # rows 572-586 of CODE
    assert cn.find_target(R(315, 575, 457, 590), conn, CODE) == (0, "bracket")


def test_note_without_connector_uses_its_row():
    assert cn.find_target(R(219, 582, 300, 588), None, CODE) == (1, "position")


def test_note_with_no_listing_on_the_page_stays_a_paragraph():
    assert cn.find_target(R(219, 582, 300, 588), None, []) is None


def test_connector_index_prefers_the_nearest_bar_sideways():
    near = cn.connectors(ARROW)[0]                          # bar at x=214, rows 550-586
    far = cn.connectors([R(80.1, 550.0, 80.3, 586.0)])[0]   # bar at x=80, same rows
    conns = [far, near]
    # text right of the arrow's bar, beside it in the same rows
    assert cn.connector_index(R(219, 550, 306, 559), conns) == 1


# -- comment text ------------------------------------------------------------
def test_comment_keeps_the_indent_and_the_words():
    text = "Locks the mutex before entering the critical section"
    lines = cn.comment_lines(text, indent=8, width=60)
    assert all(len(part) <= 60 for part in lines)
    assert all(part.startswith(" " * 8 + "// ") for part in lines)
    words = " ".join(part.strip()[3:] for part in lines)
    assert words == text


def test_comment_wraps_long_text_to_several_lines():
    lines = cn.comment_lines("Starts goroutine and shares memory at the variable reference",
                             indent=4, width=60)
    assert len(lines) == 2
    assert lines[0].startswith("    // Starts")


# -- pictures beside code -----------------------------------------------------
def _line(text, x0, y0, x1, y1, mono=False):
    rect = R(x0, y0, x1, y1)
    return Line(rect=rect, page=0, spans=[Span(text=text, font="x", size=8.0, bold=False,
                                               italic=False, mono=mono, rect=rect)])


def test_picture_sharing_a_row_with_code_is_beside_code():
    lines = [_line("count := 5", 93, 581, 175, 589, mono=True)]
    assert _beside_code(R(200, 570, 300, 600), lines, ["code"])
    assert not _beside_code(R(200, 650, 300, 700), lines, ["code"])
