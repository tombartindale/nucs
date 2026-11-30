"""bcn render: the slide PNGs, and the second, full-bleed set bcn compose uses for every
arrangement except side_by_side (see tooling/bcn/commands/render.py's marp_source/render_topic)."""

from __future__ import annotations

import pytest

from bcn.commands.render import marp_source
from bcn.config import load_theme
from bcn.markdown import parse
from bcn.tree import Topic

from .test_bumpers import _needs_tools
from .test_cli import bcn


def test_marp_source_full_bleed_removes_safe_right_padding(tree):
    """The mechanism itself, without a slow end-to-end render: the default theme reserves
    half the frame (safe_area.right = 0.5); passing safe_right=1.0 must zero that padding."""
    theme = load_theme(tree, "default")
    p = parse(tree / "KV7015/U01/T01/topic.md")
    reserved = marp_source(p, theme, "en")
    full = marp_source(p, theme, "en", safe_right=1.0)
    safe_right_px = round(theme.width * (1 - theme.safe_right))
    assert f"--bcn-safe-right: {safe_right_px}px;" in reserved and safe_right_px > 0
    assert "--bcn-safe-right: 0px;" in full
    assert reserved != full


def test_render_produces_reserved_and_full_bleed_slide_sets(tree, capsys):
    _needs_tools(tree)
    t = Topic(tree, "KV7015", "U01", "T01")
    bcn(capsys, "validate", str(t.dir))
    code, env = bcn(capsys, "render", str(t.dir))
    assert code == 0, env["diagnostics"]

    n = len(parse(t.src("en")).slides)
    reserved = t.slide_pngs("en")
    full = t.slide_pngs("en", full_bleed=True)
    assert len(reserved) == n and len(full) == n
    assert t.slides_dir("en", full_bleed=True) == t.slides_dir("en").parent / "en-full"

    for i in range(1, n + 1):
        assert (t.slides_dir("en") / t.slide_name(i, "en")).is_file()
        assert (t.slides_dir("en", full_bleed=True) / t.slide_name(i, "en")).is_file()

    # The PDF is a human-review artefact of the reserved render only; the full-bleed pass
    # never produces one.
    assert t.deck_pdf("en").is_file()

    # Re-running without changes skips both passes (render is a single try_skip step).
    code, env = bcn(capsys, "render", str(t.dir))
    assert code == 0 and env["results"][0]["skipped"] is True


def test_render_prints_the_handout(tree, capsys):
    """English render also prints build/handout.en.pdf: each slide with what is said over it,
    for the translator's batch. A render from before that, with no handout, is out of date."""
    _needs_tools(tree)
    t = Topic(tree, "KV7015", "U01", "T01")
    bcn(capsys, "validate", str(t.dir))
    code, env = bcn(capsys, "render", str(t.dir))
    assert code == 0, env["diagnostics"]
    handout = t.handout_pdf()
    assert handout.is_file() and handout.read_bytes().startswith(b"%PDF")
    assert "handout" in {a["kind"] for a in env["artifacts"]} | {a["kind"] for r in env["results"] for a in r.get("artifacts", [])}

    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["steps"]["render"]["fresh"] is True
    handout.unlink()
    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["steps"]["render"]["fresh"] is False
    code, env = bcn(capsys, "render", str(t.dir))
    assert code == 0 and env["results"][0]["skipped"] is False and handout.is_file()


# -- slide diagrams: SVG with live text, drawn with the theme's fonts ----------------------------

DIAGRAM = b'''<svg xmlns="http://www.w3.org/2000/svg" width="400" height="120" viewBox="0 0 400 120">
<text x="15" y="35" font-family="Arial" font-size="18">Input data</text>
<text x="15" y="95" font-family="Arial" font-size="18">Model</text></svg>'''


def _diagram_topic(tree, zh_words):
    from bcn.diagram import apply_strings
    from .conftest import topic_md
    t = Topic(tree, "KV7015", "U01", "T01")
    (t.dir / "assets").mkdir()
    (t.dir / "assets/pipeline.svg").write_bytes(DIAGRAM)
    (t.dir / "assets/photo.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>')
    if zh_words:
        (t.dir / "assets/pipeline.zh.svg").write_bytes(apply_strings(DIAGRAM, zh_words))
    md = topic_md(lang="zh", say=False).replace(
        "- Point two\n", "- Point two\n\n![P](./assets/pipeline.svg)\n\n![Q](assets/photo.svg)\n", 1)
    t.src("zh").write_text(md)
    return t


def test_a_mandarin_diagram_is_drawn_from_a_copy_carrying_the_theme_font(tree, tmp_path):
    from bcn.commands.render import prepare_diagrams
    from bcn.diagram import strings
    t = _diagram_topic(tree, ["输入数据", "模型"])
    theme = load_theme(tree, "default")
    p = parse(t.src("zh"))
    diagrams = prepare_diagrams(t, p, theme, "zh", tmp_path)
    assert list(diagrams) == ["assets/pipeline.svg"], "the outlined SVG has no text to style"
    copy = diagrams["assets/pipeline.svg"].read_bytes()
    assert strings(copy) == ["输入数据", "模型"] and b"@font-face" in copy and b"data:font/" in copy
    deck = marp_source(p, theme, "zh", topic=t, diagrams=diagrams)
    assert "](diagrams/01.svg)" in deck and "](../../assets/photo.svg)" in deck
    assert prepare_diagrams(t, parse(t.src("zh")), theme, "en", tmp_path / "en") == {}, "English keeps its own fonts"


def test_a_much_wider_translated_label_is_flagged(tree, tmp_path):
    from bcn import tools
    from bcn.commands.render import check_diagram_widths, prepare_diagrams
    from bcn.config import load
    from bcn.envelope import Fail, TopicResult
    try:
        tl = tools.require(load(tree), "chrome")
    except Fail as e:
        pytest.skip(f"pinned Chrome not installed: {e.diagnostic.message}")
    t = _diagram_topic(tree, ["输入数据", "这是一个非常非常长的模型名称"])
    diagrams = prepare_diagrams(t, parse(t.src("zh")), load_theme(tree, "default"), "zh", tmp_path)
    r = TopicResult(t.id, t.rel)
    check_diagram_widths(t, r, tl, diagrams, "zh")
    wide = [d for d in r.diagnostics if d.code == "RENDER_DIAGRAM_TEXT_WIDE"]
    assert len(wide) == 1 and "这是一个非常非常长的模型名称" in wide[0].message and wide[0].level == "warn"
