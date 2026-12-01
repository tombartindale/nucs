"""bcn diagram: a slide's PNG figure redrawn as an SVG with live text, so its words go to the translator."""

from __future__ import annotations

import json

from bcn.cli import main
from bcn.commands.translation import text_diagrams
from bcn.tree import Topic

from .conftest import topic_md

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 600" width="1200" height="600">'
       '<rect x="10" y="10" width="300" height="100"/><text x="20" y="60" font-size="28">Broad topic</text>'
       '<text x="400" y="60" font-size="28"><tspan>Focused</tspan><tspan x="400" dy="32">question</tspan></text></svg>')


def bcn(capsys, *args):
    code = main([*args, "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def codes(env):
    return [d["code"] for d in env["diagnostics"]]


def _topic(tree):
    t = Topic(tree, "KV7015", "U01", "T01")
    (t.dir / "assets").mkdir()
    (t.dir / "assets/funnel.png").write_bytes(PNG)
    (t.dir / "assets/photo.png").write_bytes(PNG)
    md = topic_md().replace("- Point two\n", "- Point two\n\n![A funnel](./assets/funnel.png)\n", 1)
    md = md.replace("# Slide 3 heading\n", "# Slide 3 heading\n\n![The funnel again](assets/funnel.png \"Funnel\")\n")
    md = md.replace("# Slide 4 heading\n", "# Slide 4 heading\n\n![A photo](assets/photo.png)\n")
    (t.dir / "topic.md").write_text(md)
    (t.dir / "topic.zh.md").write_text(md.replace("lang: en", "lang: zh"))
    return t


def test_lists_diagrams_and_the_images_that_are_not(tree, capsys):
    t = _topic(tree)
    code, env = bcn(capsys, "diagram", str(t.dir))
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert r["diagrams"] == [] and r["other_images"] == ["assets/funnel.png", "assets/photo.png"]
    assert r["diagrams_md"] is None


def test_svg_replaces_the_png_on_every_slide_and_its_words_go_to_the_translator(tree, capsys, tmp_path):
    t = _topic(tree)
    (tmp_path / "d.svg").write_text(SVG)
    code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / "d.svg"))
    assert code == 0, env["diagnostics"]
    assert "DIAGRAM_SAVED" in codes(env) and "DIAGRAM_LAYOUT" not in codes(env)
    r = env["results"][0]
    assert r["svg"] == "assets/funnel.svg" and r["words"] == ["Broad topic", "Focused | question"]
    assert (t.dir / "assets/funnel.svg").read_text() == SVG
    assert (t.dir / "assets/funnel.png").is_file()  # kept, just no longer shown
    for name in ("topic.md", "topic.zh.md"):
        text = (t.dir / name).read_text()
        assert "funnel.png" not in text, name
        assert "![A funnel](assets/funnel.svg)" in text and '![The funnel again](assets/funnel.svg "Funnel")' in text
        assert "![A photo](assets/photo.png)" in text
    assert len(list((t.dir / ".history").glob("topic*.md"))) == 2
    # What bcn translation will send: one numbered line per <text>, a | where a label breaks.
    assert [(rel, [p.text for p in ps]) for rel, ps in text_diagrams(t)] == [("funnel.svg", ["Broad topic", "Focused | question"])]
    assert "1. Broad topic\n2. Focused | question\n" in r["diagrams_md"] and "A | marks a line break" in r["diagrams_md"] and r["other_images"] == ["assets/photo.png"]


def test_refuses_what_could_not_be_translated_by_its_words(tree, capsys, tmp_path):
    t = _topic(tree)
    before = (t.dir / "topic.md").read_text()
    cases = {
        "outlines.svg": ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0L5 5"/></svg>', "DIAGRAM_NO_TEXT"),
        "html.svg": ("<html><body>no</body></html>", "DIAGRAM_INVALID"),
        "broken.svg": ("<svg><text>oops</svg>", "DIAGRAM_INVALID"),
    }
    for name, (body, code_) in cases.items():
        (tmp_path / name).write_text(body)
        code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / name))
        assert code != 0 and codes(env) == [code_], name
    (tmp_path / "d.svg").write_text(SVG)
    for image, code_ in (("assets/missing.png", "DIAGRAM_NOT_ON_SLIDE"), ("topic.md", "USAGE"), ("assets/../topic.png", "USAGE")):
        code, env = bcn(capsys, "diagram", str(t.dir), "--image", image, "--from", str(tmp_path / "d.svg"))
        assert code != 0 and codes(env) == [code_], image
    assert (t.dir / "topic.md").read_text() == before and not (t.dir / "assets/funnel.svg").exists()


def test_a_different_svg_already_there_needs_replace(tree, capsys, tmp_path):
    t = _topic(tree)
    (t.dir / "assets/funnel.svg").write_text("<svg/>")
    (tmp_path / "d.svg").write_text(SVG)
    code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / "d.svg"))
    assert code != 0 and codes(env) == ["DIAGRAM_EXISTS"]
    assert "funnel.png" in (t.dir / "topic.md").read_text()
    code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / "d.svg"), "--replace")
    assert code == 0 and (t.dir / "assets/funnel.svg").read_text() == SVG


def test_a_saved_diagram_is_revised_in_place(tree, capsys, tmp_path):
    t = _topic(tree)
    (tmp_path / "d.svg").write_text(SVG)
    bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / "d.svg"))
    md = (t.dir / "topic.md").read_text()
    (tmp_path / "d2.svg").write_text(SVG.replace("Broad", "Wide"))
    for image in ("assets/funnel.svg", "assets/funnel.png"):  # as itself, or as the image it replaced
        code, env = bcn(capsys, "diagram", str(t.dir), "--image", image, "--from", str(tmp_path / "d2.svg"))
        assert code != 0 and codes(env) == ["DIAGRAM_EXISTS"], image
    code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.svg", "--from", str(tmp_path / "d2.svg"), "--replace")
    assert code == 0, env["diagnostics"]
    assert env["results"][0]["words"][0] == "Wide topic" and env["results"][0]["rewritten"] == []
    assert (t.dir / "topic.md").read_text() == md


def test_warns_about_layout_and_a_translated_png_left_behind(tree, capsys, tmp_path):
    t = _topic(tree)
    (t.dir / "assets/funnel.zh.png").write_bytes(PNG)
    (tmp_path / "d.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><text>Words</text>'
                                    '<image href="x.png"/></svg>')
    code, env = bcn(capsys, "diagram", str(t.dir), "--image", "assets/funnel.png", "--from", str(tmp_path / "d.svg"))
    assert code == 0, env["diagnostics"]
    assert codes(env).count("DIAGRAM_LAYOUT") == 3 and "DIAGRAM_TRANSLATION_PENDING" in codes(env)
