"""bcn.diagram: the words of a slide diagram (SVG with live text), out and back in."""

from __future__ import annotations

import pytest

from bcn.diagram import DiagramError, apply_strings, has_text, strings

SVG = b'''<?xml version="1.0"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" viewBox="0 0 200 100">
  <!-- drawn by Claude -->
  <rect inkscape:label="box" x="0" y="0" width="80" height="40"/>
  <text x="10" y="20" font-family="Arial">Input &amp; output</text>
  <text x="10" y="60">
    <tspan x="10" dy="0">Hidden</tspan>
    <tspan x="10" dy="12">layer</tspan>
  </text>
</svg>'''


def test_words_come_out_in_document_order_one_per_run():
    assert strings(SVG) == ["Input & output", "Hidden", "layer"]


def test_putting_the_same_words_back_changes_nothing():
    assert apply_strings(SVG, strings(SVG)) == SVG


def test_translated_words_replace_only_the_text():
    zh = apply_strings(SVG, ["输入 & 输出", "隐藏", "层"])
    assert strings(zh) == ["输入 & 输出", "隐藏", "层"]
    assert b"<text x=\"10\" y=\"20\" font-family=\"Arial\">\xe8\xbe\x93\xe5\x85\xa5 &amp; " in zh
    assert zh.replace("输入 &amp; 输出".encode(), b"Input &amp; output").replace("隐藏".encode(), b"Hidden") \
        .replace("层".encode(), b"layer") == SVG, "everything but the words is byte-for-byte the same"


def test_the_wrong_number_of_translations_is_refused():
    with pytest.raises(DiagramError):
        apply_strings(SVG, ["one", "two"])


def test_an_svg_with_its_words_as_outlines_has_no_text():
    assert not has_text(b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0L1 1"/></svg>')
    assert has_text(SVG)


@pytest.mark.parametrize("bad", [
    b'<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg"><text>&a;</text></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><text>unclosed</svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><text><![CDATA[x]]></text></svg>',
])
def test_unsafe_or_broken_svg_is_refused(bad):
    with pytest.raises(DiagramError):
        strings(bad)
    assert not has_text(bad)


# -- phrases: one per <text>, lines joined with " | ", figures left out --------------------------

from bcn.diagram import apply_phrases, phrases, to_translate, with_pipes  # noqa: E402

LABELS = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">
  <text x="100" y="50" text-anchor="middle"><tspan x="100" y="50">Assign</tspan><tspan x="100" y="78">driver</tspan></text>
  <text x="10" y="290">0</text><text x="40" y="290">+3</text><text x="70" y="290">4.5</text><text x="99" y="290">10 %</text>
  <text x="200" y="20">about <tspan font-weight="bold">31</tspan> minutes</text>
  <text x="200" y="40">km</text>
  <text x="300" y="100">
    <tspan x="300" dy="0">Route</tspan>
    <tspan x="300" dy="1.1em">to</tspan>
    <tspan x="300" dy="1.1em">depot</tspan>
  </text>
  <text x="300" y="200"><tspan x="300">One line</tspan></text>
  <text x="300" y="250"></text>
</svg>'''


def test_each_text_element_is_one_phrase_numbered_by_its_place():
    assert [(p.number, p.text, p.translatable) for p in phrases(LABELS)] == [
        (1, "Assign | driver", True), (2, "0", False), (3, "+3", False), (4, "4.5", False), (5, "10 %", False),
        (6, "about 31 minutes", True), (7, "km", True), (8, "Route | to | depot", True), (9, "One line", True)]
    assert [p.number for p in to_translate(LABELS)] == [1, 6, 7, 8, 9]


def test_giving_every_phrase_back_unchanged_changes_nothing():
    assert apply_phrases(LABELS, {p.number: p.text for p in phrases(LABELS)}) == LABELS


def test_more_lines_continue_at_the_labels_own_spacing():
    zh = apply_phrases(LABELS, {1: "分配 | 给 | 司机", 8: "前往 | 车场 | 路线 | 图"})
    assert '<tspan x="100" y="50">分配</tspan><tspan x="100" y="78">给</tspan><tspan x="100" y="106">司机</tspan>'.encode() in zh
    assert ('<tspan x="300" dy="1.1em">车场</tspan>\n    <tspan x="300" dy="1.1em">路线</tspan>\n'
            '    <tspan x="300" dy="1.1em">图</tspan>\n  </text>').encode() in zh


def test_fewer_lines_drop_the_spare_tspans():
    zh = apply_phrases(LABELS, {8: "前往车场"})
    assert '<text x="300" y="100">\n    <tspan x="300" dy="0">前往车场</tspan>\n  </text>'.encode() in zh


def test_a_single_line_label_given_a_break_gets_tspans_at_1_2em():
    zh = apply_phrases(LABELS, {9: "一 | 行", 7: "公里 | 数"})
    assert '<tspan x="300">一</tspan><tspan x="300" dy="1.2em">行</tspan></text>'.encode() in zh
    assert '<text x="200" y="40"><tspan x="200">公里</tspan><tspan x="200" dy="1.2em">数</tspan></text>'.encode() in zh


def test_a_label_with_inline_styling_takes_its_translation_whole():
    zh = apply_phrases(LABELS, {6: "约31分钟"})
    assert phrases(zh)[5].text == "约31分钟"


def test_a_number_that_is_not_a_phrase_is_refused():
    with pytest.raises(DiagramError):
        apply_phrases(LABELS, {10: "x"})


def test_a_literal_pipe_in_a_label_is_found():
    assert with_pipes(LABELS) == []
    assert with_pipes(b'<svg xmlns="http://www.w3.org/2000/svg"><text>A | B</text></svg>') == [1]
