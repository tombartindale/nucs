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
