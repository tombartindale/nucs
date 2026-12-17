"""bcn translation: assignment-N.md / activity.md documents riding along with topics."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from bcn.cli import main

ASSIGNMENT = """# Assignment 1: A research proposal

**What you are asked to do.** Write a short proposal.

**What you submit.** One PDF.

**Marking criteria.** Clarity of the question.

**Outcomes addressed.** LO1

**Before attempting this.** Units 1 to 3.
"""

COURSE_MAP = """# KV7015 Test module

## Learning outcomes

- **LO1** Do the first thing.
"""

QUIZ_EN = """---
unit: KV7015-U01
type: quiz
lang: en
---

# Unit 1 — Check your understanding

## Question 1

What is the answer?

- (a) Wrong → No.
- (b) Right ✔ → Yes.
"""


def bcn(capsys, *args):
    code = main([*args, "--quiet"])
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def doc_only_module(tmp_path: Path) -> Path:
    """A module with course-map.md and a ready assignment-1.md, but no units/topics at
    all — isolates assessment-document export from topic readiness, which needs a real
    edited video and SRT to satisfy."""
    root = tmp_path / "prog"
    mdir = root / "KV7015"
    mdir.mkdir(parents=True)
    (root / "programme.toml").write_text('[programme]\nname = "test"\n')
    (mdir / "course-map.md").write_text(COURSE_MAP)
    (mdir / "assignment-1.md").write_text(ASSIGNMENT)
    return root


def test_export_includes_a_ready_assignment_document(doc_only_module, capsys):
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--export")
    assert code == 0, env["diagnostics"]
    assert env["batch"]
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read(f"manifest.json"))
    assert "KV7015-assignment-1.md" in names
    assert any(f["name"] == "KV7015-assignment-1.md" for f in manifest["files"])
    assert "assessments:en" in manifest["include"] and manifest["return"]


def test_export_sends_a_document_that_is_not_ready_and_says_so(doc_only_module, capsys):
    # Missing every required section but the first: it still goes, with a warning.
    (doc_only_module / "KV7015" / "assignment-1.md").write_text("# Assignment 1\n\n**What you are asked to do.** Do it.\n")
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--export")
    assert code == 0, env["diagnostics"]
    warned = [d for d in env["diagnostics"] if d["code"] == "XL_NOT_READY"]
    assert warned and warned[0]["level"] == "warn" and warned[0]["file"] == "KV7015/assignment-1.md"
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        assert "KV7015-assignment-1.md" in z.namelist()


def test_export_with_nothing_in_scope_makes_no_zip(doc_only_module, capsys):
    (doc_only_module / "KV7015" / "assignment-1.md").unlink()
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--export")
    assert "zip" not in env
    assert any(d["code"] == "XFER_NOTHING_TO_EXPORT" for d in env["diagnostics"])


def test_import_places_assignment_and_activity_translations(doc_only_module, tmp_path, capsys):
    unit_dir = doc_only_module / "KV7015" / "U01"
    unit_dir.mkdir()
    (unit_dir / "activity.md").write_text(QUIZ_EN)
    zpath = tmp_path / "returned.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-assignment-1.zh.md", "# 作业一：研究计划\n\n## Brief\n\n写一份简短的计划。\n\n## Outcomes\n\nLO1\n\n## Assessment criteria\n\n- 问题的清晰度\n")
        z.writestr("KV7015-U01-activity.zh.md", "---\nunit: KV7015-U01\ntype: quiz\nlang: zh\n---\n\n# 第一单元 — 检查你的理解\n\n## 问题一\n\n答案是什么？\n\n- (a) 错 → 不对。\n- (b) 对 ✔ → 是的。\n")
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    assert (doc_only_module / "KV7015" / "assignment-1.zh.md").is_file()
    assert (unit_dir / "activity.zh.md").is_file()
    paths = {r["topic"] for r in env["results"]}
    assert "KV7015/assignment-1.zh.md" in paths and "KV7015/U01/activity.zh.md" in paths
    assert env.get("return_to_translator") == []


def test_import_flags_quiz_that_changes_the_correct_answer(doc_only_module, tmp_path, capsys):
    unit_dir = doc_only_module / "KV7015" / "U01"
    unit_dir.mkdir()
    (unit_dir / "activity.md").write_text(QUIZ_EN)
    zpath = tmp_path / "returned.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        # The translation flips which option is correct: (a) is now marked right, not (b).
        z.writestr("KV7015-U01-activity.zh.md",
                   "---\nunit: KV7015-U01\ntype: quiz\nlang: zh\n---\n\n# 第一单元\n\n## 问题一\n\n答案是什么？\n\n"
                   "- (a) 对 ✔ → 是的。\n- (b) 错 → 不对。\n")
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--import", str(zpath))
    assert code == 1  # QUIZ_ZH_PARITY is an error-level diagnostic
    codes = [x["code"] for x in env["return_to_translator"]]
    assert "QUIZ_ZH_PARITY" in codes


def _subtitled(tree, capsys) -> Path:
    """A topic whose English SRT has been through bcn subtitles (no video, no render): ready to
    send for translation (same construction as test_cli.test_translation_ready_without_video)."""
    from bcn.markdown import parse
    from .conftest import age
    t = tree / "KV7015/U01/T01"
    blocks, time_ = [], 0.5
    for s in parse(t / "topic.md").slides:
        for sentence in [x.strip() + "." for x in s.say_text.split(".") if x.strip()]:
            a, b = time_, time_ + len(sentence.split()) / 2.5
            blocks.append(f"{len(blocks) + 1}\n00:{int(a // 60):02d}:{a % 60:06.3f} --> 00:{int(b // 60):02d}:{b % 60:06.3f}\n{sentence}\n")
            time_ = b + 0.1
    (t / "edit").mkdir()
    (t / "edit/master.srt").write_text("\n".join(
        "\n".join(ln.replace(".", ",") if "-->" in ln else ln for ln in blk.splitlines()) + "\n" for blk in blocks))
    for f in ("topic.md", "edit/master.srt"):
        age(t / f, 30)
    for cmd in ("validate", "cues", "subtitles"):
        code, env = bcn(capsys, cmd, str(t))
        assert code == 0, (cmd, env["diagnostics"])
    return t


def _batch_names(tree, env) -> set[str]:
    """The file names in the export's zip."""
    with zipfile.ZipFile(tree / env["zip"]) as z:
        return {Path(n).name for n in z.namelist()}


def test_export_includes_the_handout_when_the_slides_are_rendered(tree, capsys):
    """The handout (each slide with what is said over it) goes in the batch for context. It is
    not a condition of sending: without a current one the topic still goes, with a warning."""
    t = _subtitled(tree, capsys)
    tid = "KV7015-U01-T01"
    code, env = bcn(capsys, "translation", str(t), "--export")
    assert code == 0, env["diagnostics"]
    assert f"{tid}.slides.md" in _batch_names(tree, env) and f"{tid}.handout.en.pdf" not in _batch_names(tree, env)
    warned = [d for d in env["diagnostics"] if d["code"] == "XL_NO_HANDOUT"]
    assert len(warned) == 1 and warned[0]["level"] == "warn"

    (t / "build/handout.en.pdf").write_bytes(b"%PDF-1.4 stand-in")  # newer than topic.md
    code, env = bcn(capsys, "translation", str(t), "--export")
    assert code == 0, env["diagnostics"]
    assert f"{tid}.handout.en.pdf" in _batch_names(tree, env)
    assert not [d for d in env["diagnostics"] if d["code"] == "XL_NO_HANDOUT"]


def test_export_sends_an_outdated_handout_under_its_own_name(tree, tmp_path, capsys):
    """A handout older than the script still goes, named as outdated, with a warning; a batch
    sent back whole with it inside is still fine on import."""
    from .conftest import age
    t = _subtitled(tree, capsys)
    tid = "KV7015-U01-T01"
    (t / "build/handout.en.pdf").write_bytes(b"%PDF-1.4 stand-in")
    age(t / "build/handout.en.pdf", 120)  # topic.md was aged 30 s: the handout predates it
    code, env = bcn(capsys, "translation", str(t), "--export")
    assert code == 0, env["diagnostics"]
    names = _batch_names(tree, env)
    assert f"{tid}.outdated.handout.en.pdf" in names and f"{tid}.handout.en.pdf" not in names
    codes = {d["code"] for d in env["diagnostics"]}
    assert "XL_HANDOUT_OUTDATED" in codes and "XL_NO_HANDOUT" not in codes
    with zipfile.ZipFile(tree / env["zip"]) as z:
        assert "outdated.handout" in json.loads(z.read(f"manifest.json"))["return"]
        z.extractall(tmp_path / "back")
    code, env = bcn(capsys, "translation", str(t), "--import", str(tmp_path / "back"))
    assert not [d for d in env["diagnostics"] if d["code"] == "XL_UNKNOWN_FILE" and "handout" in d["message"]]


def test_import_ignores_a_returned_handout(tree, tmp_path, capsys):
    """A translator who sends the whole batch back, handout included, gets no warning for it."""
    t = _subtitled(tree, capsys)
    back = tmp_path / "back"
    back.mkdir()
    (back / "KV7015-U01-T01.handout.en.pdf").write_bytes(b"%PDF-1.4 stand-in")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert "XL_UNKNOWN_FILE" not in {d["code"] for d in env["diagnostics"]}, env["diagnostics"]


def test_import_of_slides_alone_is_fine_when_the_subtitles_are_already_in(tree, tmp_path, capsys):
    """Re-sent slides (or a single upload from the Transfer page) don't need the SRT with them."""
    from .test_rules import zh_md
    t = _subtitled(tree, capsys)
    back = tmp_path / "back"
    back.mkdir()
    (back / "KV7015-U01-T01.zh.md").write_text(zh_md())
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert "FS_MISSING" in {d["code"] for d in env["diagnostics"]}  # no SRT yet: still reported
    (t / "edit/master.zh.srt").write_text((t / "edit/master.srt").read_text())
    (back / "KV7015-U01-T01.zh.md").write_text(zh_md() + "\n")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert "FS_MISSING" not in {d["code"] for d in env["diagnostics"]}, env["results"]
    assert (t / "topic.zh.md").read_text() == zh_md() + "\n"


def test_import_sets_lang_zh_in_the_front_matter(tree, tmp_path, capsys):
    """Translators leave `lang: en` as they found it; the import puts it right, not the translator."""
    from .test_rules import zh_md
    from bcn.commands.translation import _set_lang_zh
    t = _subtitled(tree, capsys)
    back = tmp_path / "back"
    back.mkdir()
    returned = zh_md().replace("lang: zh", "lang: en", 1)
    assert returned != zh_md()
    (back / "KV7015-U01-T01.zh.md").write_text(returned)
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert (t / "topic.zh.md").read_text() == zh_md()
    assert "MD_FRONT_MATTER_VALUE" not in {d["code"] for d in env["diagnostics"]}
    assert any("lang was set to zh" in d["message"] for d in env["diagnostics"] if d["code"] == "XL_IMPORTED")
    # Quoted, missing, BOM and CRLF variants; already-zh and no front matter are left alone.
    assert _set_lang_zh(b'---\ntitle: x\nlang: "en"\n---\nbody') == (b"---\ntitle: x\nlang: zh\n---\nbody", True)
    assert _set_lang_zh(b"---\ntitle: x\n---\nbody") == (b"---\ntitle: x\nlang: zh\n---\nbody", True)
    assert _set_lang_zh("﻿---\r\nlang: en\r\n---\r\nb".encode()) == ("﻿---\r\nlang: zh\r\n---\r\nb".encode(), True)
    assert _set_lang_zh(b"---\nlang: zh\n---\nb") == (b"---\nlang: zh\n---\nb", False)
    assert _set_lang_zh(b"# no front matter\n") == (b"# no front matter\n", False)
    # Only the front matter: a `lang:` line in the body stays as written.
    assert _set_lang_zh(b"---\nlang: en\n---\nlang: en\n")[0] == b"---\nlang: zh\n---\nlang: en\n"


_PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                     "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def test_export_includes_the_images_the_slides_show(tree, capsys):
    """Each topic's slide images ride along for context, under the names topic.md gives them;
    an asset no slide shows stays behind, and nothing goes twice."""
    from .conftest import topic_md
    t = tree / "KV7015/U01/T01"
    (t / "assets/fig").mkdir(parents=True)
    for name in ("fig/diagram.png", "photo.png", "unused.png"):
        (t / "assets" / name).write_bytes(_PNG)
    md = topic_md().replace("- Point two\n", "- Point two\n\n![A diagram](assets/fig/diagram.png)\n", 2)
    md = md.replace("# Slide 4 heading\n", "# Slide 4 heading\n\n![A photo](./assets/photo.png)\n")
    (t / "topic.md").write_text(md)
    _subtitled(tree, capsys)
    tid = "KV7015-U01-T01"
    code, env = bcn(capsys, "translation", str(t), "--export")
    assert code == 0, env["diagnostics"]
    with zipfile.ZipFile(tree / env["zip"]) as z:
        names = z.namelist()
        manifest = json.loads(z.read(f"manifest.json"))
        assert z.read(f"{tid}.images/fig/diagram.png") == _PNG
    images = sorted(n for n in names if ".images/" in n)
    assert images == [f"{tid}.images/fig/diagram.png", f"{tid}.images/photo.png"]
    assert {f["name"] for f in manifest["files"]} >= set(images)
    assert ".images/" in manifest["return"]


def test_import_places_translated_images_beside_the_english(tree, tmp_path, capsys):
    """A returned image becomes assets/<name>.zh.<ext>, whether the batch comes back zipped or as a
    folder; one sent back unchanged keeps the English, and an unknown name is reported, not placed."""
    t = _subtitled(tree, capsys)
    (t / "assets/fig").mkdir(parents=True)
    (t / "assets/fig/diagram.png").write_bytes(_PNG)
    (t / "assets/photo.png").write_bytes(_PNG)
    zh = _PNG + b"translated"
    zpath = tmp_path / "back.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("batch/KV7015-U01-T01.images/fig/diagram.png", zh)
        z.writestr("batch/KV7015-U01-T01.images/photo.png", _PNG)
        z.writestr("batch/KV7015-U01-T01.images/new.png", zh)
        z.writestr("batch/manifest.json", "{}")
    code, env = bcn(capsys, "translation", str(t), "--import", str(zpath))
    assert (t / "assets/fig/diagram.zh.png").read_bytes() == zh
    assert (t / "assets/photo.zh.png").read_bytes() == _PNG, "returned unchanged: placed, as needing no translation"
    assert not list(t.rglob("new*.png"))
    r = env["results"][0]
    assert r["images"] == {"fig/diagram.png": "placed", "photo.png": "same as English"}
    unknown = [d for d in env["diagnostics"] if d["code"] == "XL_UNKNOWN_FILE"]
    assert len(unknown) == 1 and "new.png" in unknown[0]["message"], "only the image the topic doesn't have"

    back = tmp_path / "back"
    (back / "KV7015-U01-T01.images/fig").mkdir(parents=True)
    (back / "KV7015-U01-T01.images/fig/diagram.png").write_bytes(zh + b" v2")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert env["results"][0]["images"] == {"fig/diagram.png": "replaced"}
    assert (t / "assets/fig/diagram.zh.png").read_bytes() == zh + b" v2"


def test_mandarin_render_draws_the_translated_image(tree):
    from bcn.commands.render import marp_source
    from bcn.config import load_theme
    from bcn.markdown import parse
    from bcn.tree import Topic
    from .conftest import topic_md
    t = Topic(tree, "KV7015", "U01", "T01")
    (t.dir / "assets").mkdir()
    for name in ("a.png", "a.zh.png", "b.png"):
        (t.dir / "assets" / name).write_bytes(_PNG)
    md = topic_md(lang="zh", say=False).replace("- Point two\n", "- Point two\n\n![A](./assets/a.png)\n\n![B](assets/b.png)\n", 1)
    t.src("zh").write_text(md)
    assert t.asset("./assets/a.png", "zh") == t.dir / "assets/a.zh.png"
    assert t.asset("assets/b.png", "zh") == t.dir / "assets/b.png", "no translation: the English"
    assert t.asset("assets/a.png", "en") == t.dir / "assets/a.png"
    deck = marp_source(parse(t.src("zh")), load_theme(tree, "default"), "zh", topic=t)
    assert "](../../assets/a.zh.png)" in deck and "](../../assets/b.png)" in deck


def test_a_lone_image_finds_its_slide_image_by_name_and_status_shows_it(tree, tmp_path, capsys):
    """One image dropped on the Transfer page arrives as <topic_id>.images/<file name>: it finds
    assets/fig/diagram.png by name, and status counts it translated."""
    from .conftest import topic_md
    t = tree / "KV7015/U01/T01"
    (t / "assets/fig").mkdir(parents=True)
    (t / "assets/fig/diagram.png").write_bytes(_PNG)
    (t / "assets/photo.png").write_bytes(_PNG)
    md = topic_md().replace("- Point two\n", "- Point two\n\n![A diagram](assets/fig/diagram.png)\n", 1)
    (t / "topic.md").write_text(md.replace("# Slide 3 heading\n", "# Slide 3 heading\n\n![A photo](assets/photo.png)\n"))
    code, env = bcn(capsys, "status", str(t))
    assert env["results"][0]["slide_images"] == [
        {"path": "assets/fig/diagram.png", "translated": False, "text": False, "needed": True},
        {"path": "assets/photo.png", "translated": False, "text": False, "needed": True}]

    drop = tmp_path / "drop" / "KV7015-U01-T01.images"
    drop.mkdir(parents=True)
    (drop / "diagram.png").write_bytes(_PNG + b"zh")
    code, env = bcn(capsys, "translation", str(t), "--import", str(drop.parent))
    assert env["results"][0]["images"] == {"fig/diagram.png": "placed"}
    assert (t / "assets/fig/diagram.zh.png").read_bytes() == _PNG + b"zh"
    code, env = bcn(capsys, "status", str(t))
    assert env["results"][0]["slide_images"] == [
        {"path": "assets/fig/diagram.png", "translated": True, "text": False, "needed": True},
        {"path": "assets/photo.png", "translated": False, "text": False, "needed": True}]


# -- additional documents: extra-<name>.md in a module or a unit, only ever translated ----------

EXTRA = "# Case study\n\nSome text.\n\n## Background\n\nMore.\n\n```\n# not a heading\n```\n\n## Questions\n\n- One\n"


def test_export_sends_module_and_unit_extras_and_import_places_them(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    (mdir / "U01").mkdir()
    (mdir / "extra-case-study.md").write_text(EXTRA)
    (mdir / "U01" / "extra-notes.md").write_text("# Notes\n\nText.\n")
    (mdir / "extra-bad.name.md").write_text("# Not an extra: a dot in its name\n")
    code, env = bcn(capsys, "translation", str(mdir), "--export")
    assert code == 0, env["diagnostics"]
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
    assert {"KV7015-extra-case-study.md", "KV7015-U01-extra-notes.md"} <= names
    assert not any("bad" in n for n in names)
    assert "extra-case-study" in manifest["return"]

    # A unit-scoped export takes only that unit's extras.
    code, env = bcn(capsys, "translation", str(mdir / "U01"), "--export")
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        assert set(z.namelist()) == {"KV7015-U01-extra-notes.md", "manifest.json"}

    back = tmp_path / "back"
    back.mkdir()
    (back / "KV7015-extra-case-study.zh.md").write_text(EXTRA.replace("Case study", "案例研究"))
    (back / "KV7015-U01-extra-notes.zh.md").write_text("# 笔记\n\n## 多余的标题\n")
    code, env = bcn(capsys, "translation", str(mdir), "--import", str(back))
    assert (mdir / "extra-case-study.zh.md").read_text().startswith("# 案例研究")
    assert (mdir / "U01" / "extra-notes.zh.md").is_file(), "placed, though its headings are wrong"
    assert {d["file"] for d in env["diagnostics"] if d["code"] == "XL_EXTRA_HEADINGS"} == {"KV7015/U01/extra-notes.zh.md"}
    assert [x["code"] for x in env["return_to_translator"]] == ["XL_EXTRA_HEADINGS"]

    code, env = bcn(capsys, "status", str(mdir))
    assert env["summary"]["modules"]["KV7015"]["extras"] == [
        {"path": "KV7015/extra-case-study.md", "translated": True, "stale": False},
        {"path": "KV7015/U01/extra-notes.md", "translated": True, "stale": False}]


def test_transfer_round_trips_extras_by_their_names(doc_only_module, tmp_path, capsys):
    from bcn.sync import local_to_remote, remote_to_local
    for local, remote in (("extra-case-study.md", "KV7015-extra-case-study.md"),
                          ("extra-case-study.zh.md", "KV7015-extra-case-study.zh.md"),
                          ("U01/extra-notes.md", "KV7015-U01-extra-notes.md"),
                          ("U01/extra-notes.zh.md", "KV7015-U01-extra-notes.zh.md")):
        assert local_to_remote("KV7015", local) == remote
        assert remote_to_local("KV7015", remote) == local
    assert remote_to_local("KV7015", "U01/extra-notes.md") == "U01/extra-notes.md"  # nested
    mdir = doc_only_module / "KV7015"
    (mdir / "U01").mkdir()
    (mdir / "U01" / "extra-notes.md").write_text("# Notes\n")
    code, env = bcn(capsys, "transfer", str(mdir / "U01"), "--export")
    assert code == 0, env["diagnostics"]
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        assert "KV7015-U01-extra-notes.md" in z.namelist()


def test_status_calls_a_render_stale_when_its_handout_is_older_than_the_script(tree, capsys):
    """A render done on a runner before runners sent the handout back: render.json is current,
    but the handout left in place predates the script. The export leaves that handout out, so
    status must not show it as current."""
    from .conftest import age
    t = _subtitled(tree, capsys)
    (t / "build/handout.en.pdf").write_bytes(b"%PDF-1.4 stand-in")
    age(t / "build/handout.en.pdf", 120)          # older than topic.md (aged 30 s)
    (t / "build/render.json").write_text(json.dumps({"ok": True, "command": "render", "results": []}))

    def render_step():
        code, env = bcn(capsys, "status", str(t))
        return env["results"][0]["en"]["steps"]["render"], next(
            a for a in env["results"][0]["artifacts"] if a["key"] == "build/handout.en.pdf")

    step, row = render_step()
    assert step["fresh"] is False and row["stale"] is True
    (t / "build/handout.en.pdf").write_bytes(b"%PDF-1.4 re-rendered")   # now newer than topic.md
    step, row = render_step()
    assert step["fresh"] is True and row["stale"] is False


# -- diagrams: an SVG with live text travels as its words, numbered ------------------------------

DIAGRAM = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
  <text x="10" y="20">Input data</text>
  <text x="150" y="90">35</text>
  <text x="10" y="60"><tspan x="10">Hidden</tspan><tspan x="10" dy="12">layer</tspan></text>
</svg>'''


def _diagram_topic(tree, capsys):
    from .conftest import topic_md
    t = tree / "KV7015/U01/T01"
    (t / "assets/fig").mkdir(parents=True)
    (t / "assets/fig/pipeline.svg").write_bytes(DIAGRAM)
    (t / "assets/outlined.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>')
    md = topic_md().replace("- Point two\n", "- Point two\n\n![The pipeline](assets/fig/pipeline.svg)\n", 1)
    (t / "topic.md").write_text(md.replace("# Slide 3 heading\n", "# Slide 3 heading\n\n![A logo](assets/outlined.svg)\n"))
    return _subtitled(tree, capsys)


def test_export_sends_a_diagrams_words_numbered(tree, capsys):
    t = _diagram_topic(tree, capsys)
    tid = "KV7015-U01-T01"
    code, env = bcn(capsys, "translation", str(t), "--export")
    assert code == 0, env["diagnostics"]
    with zipfile.ZipFile(tree / env["zip"]) as z:
        text = z.read(f"{tid}.diagrams.md").decode()
        names = z.namelist()
        manifest = json.loads(z.read(f"manifest.json"))
    # One line per <text>, numbered by its place in the SVG: the figure (2) is not sent.
    assert "## fig/pipeline.svg\n\n1. Input data\n3. Hidden | layer\n" in text and "35" not in text
    assert "A | marks a line break" in text
    assert "outlined" not in text, "no live text: it goes as an image instead"
    assert f"{tid}.images/outlined.svg" in names and f"{tid}.images/fig/pipeline.svg" in names
    assert any(d["code"] == "XL_DIAGRAM_NO_TEXT" and d["file"] == "assets/outlined.svg" for d in env["diagnostics"])
    assert "diagrams.zh.md" in manifest["return"]


def test_import_builds_the_mandarin_diagram_from_its_translated_words(tree, tmp_path, capsys):
    from bcn.diagram import phrases
    t = _diagram_topic(tree, capsys)
    tid = "KV7015-U01-T01"
    code, env = bcn(capsys, "translation", str(t), "--export")
    back = tmp_path / "back"
    back.mkdir()
    # Lines come back by number, in any order; the translation decides the label's lines.
    (back / f"{tid}.diagrams.zh.md").write_text(f"# {tid} — 图表文字\n\n## fig/pipeline.svg\n\n3. 隐藏层\n1. 输入 | 数据\n")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    zh = (t / "assets/fig/pipeline.zh.svg").read_bytes()
    assert [p.text for p in phrases(zh)] == ["输入 | 数据", "35", "隐藏层"]
    assert '<text x="10" y="20"><tspan x="10">输入</tspan><tspan x="10" dy="1.2em">数据</tspan></text>'.encode() in zh
    assert '<tspan x="10">隐藏层</tspan></text>'.encode() in zh, "the spare line is dropped"
    assert b'<text x="150" y="90">35</text>' in zh
    assert env["results"][0]["images"] == {"fig/pipeline.svg": "placed"}
    assert not env["return_to_translator"]
    code, env = bcn(capsys, "status", str(t))
    assert {"path": "assets/fig/pipeline.svg", "translated": True, "text": True, "needed": True} in env["results"][0]["slide_images"]
    assert {"path": "assets/outlined.svg", "translated": False, "text": False, "needed": True} in env["results"][0]["slide_images"]


def test_import_reads_a_diagrams_file_sent_in_the_first_format(tree, tmp_path, capsys):
    """A diagrams.md exported before the format was recorded numbered every run of text in
    order (figures included): what comes back for it still lands in the right place."""
    from bcn.diagram import strings
    t = _diagram_topic(tree, capsys)
    tid = "KV7015-U01-T01"
    bcn(capsys, "translation", str(t), "--export")
    rec_path = next(t.glob("**/translation.json"))
    rec = json.loads(rec_path.read_text())
    sent = [f for f in rec["exports"][-1]["files"] if f["name"] == f"{tid}.diagrams.md"]
    assert [f.pop("format") for f in sent] == [2], "the export records the format it sent"
    rec_path.write_text(json.dumps(rec))
    back = tmp_path / "back"
    back.mkdir()
    (back / f"{tid}.diagrams.zh.md").write_text("## fig/pipeline.svg\n\n1. 输入数据\n2. 35\n3. 隐藏\n4. 层\n")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert not env["return_to_translator"]
    assert strings((t / "assets/fig/pipeline.zh.svg").read_bytes()) == ["输入数据", "35", "隐藏", "层"]


@pytest.mark.parametrize("body,why", [
    ("1. 输入数据\n", "2 numbered lines (1, 3)"),
    ("1. 输入数据\n2. 35\n3. 隐藏层\n", "2 numbered lines (1, 3)"),
    ("1. 输入数据\n3. 隐藏层\n3. 隐藏层\n", "2 numbered lines (1, 3)"),
    ("1. 输入数据\n3. |\n", "line 3 is empty"),
])
def test_import_refuses_a_diagram_whose_lines_dont_match(tree, tmp_path, capsys, body, why):
    t = _diagram_topic(tree, capsys)
    tid = "KV7015-U01-T01"
    bcn(capsys, "translation", str(t), "--export")
    back = tmp_path / "back"
    back.mkdir()
    (back / f"{tid}.diagrams.zh.md").write_text(f"## fig/pipeline.svg\n\n{body}")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert not (t / "assets/fig/pipeline.zh.svg").exists()
    sent_back = env["return_to_translator"]
    assert [x["code"] for x in sent_back] == ["XL_DIAGRAM_PARITY"] and why in sent_back[0]["message"]


def test_import_refuses_words_for_a_diagram_changed_since_it_was_sent(tree, tmp_path, capsys):
    t = _diagram_topic(tree, capsys)
    tid = "KV7015-U01-T01"
    bcn(capsys, "translation", str(t), "--export")
    (t / "assets/fig/pipeline.svg").write_bytes(DIAGRAM.replace(b"Input data", b"Raw input"))
    back = tmp_path / "back"
    back.mkdir()
    (back / f"{tid}.diagrams.zh.md").write_text("## fig/pipeline.svg\n\n1. 输入数据\n3. 隐藏层\n")
    code, env = bcn(capsys, "translation", str(t), "--import", str(back))
    assert not (t / "assets/fig/pipeline.zh.svg").exists()
    assert [x["code"] for x in env["return_to_translator"]] == ["XL_DIAGRAM_CHANGED"]


# -- a translated document goes out of date when its English changes ------------------------------

BRIEF_ZH = "# 作业一：研究计划\n\n写一份简短的计划。\n"


def _doc_states(root: Path, capsys) -> dict:
    """{path: translation_stale} for each Mandarin document, and each extra's stale, from status."""
    code, env = bcn(capsys, "status", str(root / "KV7015"))
    m = env["summary"]["modules"]["KV7015"]
    out = {d["path"]: d["translation_stale"] for d in m["documents"] if d["path"].endswith(".zh.md")}
    out.update({x["path"]: x["stale"] for x in m["extras"]})
    return out


def _return(root: Path, tmp_path: Path, capsys, files: dict[str, str]) -> None:
    back = tmp_path / f"back-{len(list(tmp_path.glob('back-*')))}"
    back.mkdir()
    for name, text in files.items():
        (back / name).write_text(text, encoding="utf-8")
    code, env = bcn(capsys, "translation", str(root / "KV7015"), "--import", str(back))
    assert any(d["code"] == "XL_IMPORTED" for d in env["diagnostics"]) or env["results"], env


def test_a_translation_goes_stale_when_its_english_body_changes(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH})
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": False}
    (mdir / "assignment-1.md").write_text(ASSIGNMENT.replace("One PDF.", "One PDF, under 2000 words."))
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": True}
    # The translator sends the new Mandarin: current again.
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH + "\n两千字以内。\n"})
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": False}


def test_cover_fields_line_endings_and_mandarin_edits_dont_make_it_stale(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    (mdir / "assignment-1.md").write_text("---\ntutor:\nyear:\n---\n\n" + ASSIGNMENT)
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH})
    # Staff fill in the run's details, and an editor saves it with CRLF and a trailing newline.
    filled = "---\ntutor: A. Tutor, a.tutor@example.ac.uk\nyear: 2026/27 Semester 1\ndeadline: 1 May\n---\n\n" + ASSIGNMENT
    (mdir / "assignment-1.md").write_bytes((filled + "\n").replace("\n", "\r\n").encode())
    (mdir / "assignment-1.zh.md").write_text(BRIEF_ZH + "改了一个字。\n", encoding="utf-8")
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": False}
    # Other front matter does count: it is part of what was translated.
    (mdir / "assignment-1.md").write_text("---\ntutor:\nlang: en\nassignment: 2\n---\n\n" + ASSIGNMENT)
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": True}


def test_a_translation_from_before_the_record_is_unknown_not_stale(doc_only_module, capsys):
    (doc_only_module / "KV7015" / "assignment-1.zh.md").write_text(BRIEF_ZH, encoding="utf-8")
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": None}


def test_english_edited_while_out_for_translation_is_stale_on_return(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    (mdir / "U01").mkdir()
    (mdir / "U01" / "extra-notes.md").write_text("# Notes\n\nText.\n")
    code, env = bcn(capsys, "translation", str(mdir), "--export")
    assert code == 0, env["diagnostics"]
    sent = json.loads((mdir / "translation.json").read_text())["documents"]
    assert set(sent) == {"assignment-1.md", "U01/extra-notes.md"} and all("sent" in v for v in sent.values())
    # The English changes while the translator has it: what comes back is of the old English.
    (mdir / "U01" / "extra-notes.md").write_text("# Notes\n\nNew text.\n")
    _return(doc_only_module, tmp_path, capsys, {"KV7015-U01-extra-notes.zh.md": "# 笔记\n\n文字。\n",
                                                 "KV7015-assignment-1.zh.md": BRIEF_ZH})
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": False, "KV7015/U01/extra-notes.md": True}
    rec = json.loads((mdir / "translation.json").read_text())["documents"]
    assert not any("sent" in v for v in rec.values()), "a return uses up what was sent"


def test_a_backup_carries_the_record_and_a_plain_transfer_is_not_a_send(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    code, env = bcn(capsys, "transfer", str(mdir), "--export")
    assert code == 0 and not (mdir / "translation.json").exists()
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH})
    code, env = bcn(capsys, "transfer", str(doc_only_module), "--export", "--full")
    assert code == 0, env["diagnostics"]
    with zipfile.ZipFile(doc_only_module / env["zip"]) as z:
        assert "state/KV7015/translation.json" in z.namelist()
    from bcn.commands.transfer import STATE_PATH_RE
    assert STATE_PATH_RE.fullmatch("KV7015/translation.json")
    assert STATE_PATH_RE.fullmatch("KV7015/U01/T01/translation.json")
    assert not STATE_PATH_RE.fullmatch("KV7015/U01/translation.json")


def test_a_batch_resending_unchanged_english_does_not_hold_back_a_later_return(doc_only_module, tmp_path, capsys):
    mdir = doc_only_module / "KV7015"
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH})
    code, env = bcn(capsys, "translation", str(mdir), "--export")  # a topic batch: the brief rides along, unchanged
    assert code == 0, env["diagnostics"]
    assert "sent" not in json.loads((mdir / "translation.json").read_text())["documents"]["assignment-1.md"]
    (mdir / "assignment-1.md").write_text(ASSIGNMENT.replace("One PDF.", "Two PDFs."))
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": True}
    # The new Mandarin, dropped on its own: current at once.
    _return(doc_only_module, tmp_path, capsys, {"KV7015-assignment-1.zh.md": BRIEF_ZH + "两个。\n"})
    assert _doc_states(doc_only_module, capsys) == {"KV7015/assignment-1.zh.md": False}


# -- --dry-run: every check, nothing written ----------------------------------------------------

def test_import_dry_run_checks_the_returned_slides_and_writes_nothing(tree, tmp_path, capsys):
    """The returned slides are checked as they would be placed (lang put right, parity against
    the English), and nothing is written: no topic.zh.md, no step file."""
    from .test_rules import zh_md
    t = _subtitled(tree, capsys)
    back = tmp_path / "back"
    back.mkdir()
    (back / "KV7015-U01-T01.zh.md").write_text(zh_md().replace("lang: zh", "lang: en", 1))
    (back / "KV7015-U01-T01.zh.srt").write_text((t / "edit/master.srt").read_text())  # left in English
    before = sorted(p.relative_to(tree) for p in tree.rglob("*"))
    code, env = bcn(capsys, "translation", str(t), "--import", str(back), "--dry-run")
    assert sorted(p.relative_to(tree) for p in tree.rglob("*")) == before
    r = env["results"][0]
    assert r["files"] == {"md": "would_place", "srt": "would_place"}
    assert r["validate_ok"] is True and r["subtitles_ok"] is False
    codes = {d["code"] for d in env["diagnostics"]}
    assert "MD_FRONT_MATTER_VALUE" not in codes and "SRT_ZH_UNTRANSLATED" in codes
    assert any("lang would be set to zh" in d["message"] for d in env["diagnostics"] if d["code"] == "XL_WOULD_IMPORT")
    # Slides that don't line up with the English go back, as a real import would say.
    (back / "KV7015-U01-T01.zh.md").write_text(zh_md(slides=5))
    code, env = bcn(capsys, "translation", str(t), "--import", str(back), "--dry-run")
    assert code == 1
    assert "MD_PARITY_COUNT" in {x["code"] for x in env["return_to_translator"]}
    assert not (t / "topic.zh.md").exists()


def test_import_dry_run_checks_documents_and_writes_nothing(doc_only_module, tmp_path, capsys):
    unit_dir = doc_only_module / "KV7015" / "U01"
    unit_dir.mkdir()
    (unit_dir / "activity.md").write_text(QUIZ_EN)
    zpath = tmp_path / "returned.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-activity.zh.md",
                   "---\nunit: KV7015-U01\ntype: quiz\nlang: zh\n---\n\n# 第一单元\n\n## 问题一\n\n答案是什么？\n\n"
                   "- (a) 对 ✔ → 是的。\n- (b) 错 → 不对。\n")
    before = sorted(p.relative_to(doc_only_module) for p in doc_only_module.rglob("*"))
    code, env = bcn(capsys, "translation", str(doc_only_module / "KV7015"), "--import", str(zpath), "--dry-run")
    assert code == 1
    assert "QUIZ_ZH_PARITY" in {x["code"] for x in env["return_to_translator"]}
    assert env["results"][0]["action"] == "would_place"
    # Nothing placed, and no record that a translation came back (doctranslation's state).
    assert sorted(p.relative_to(doc_only_module) for p in doc_only_module.rglob("*")) == before


# -- every slide image needs its Mandarin version before the Mandarin slides are finished -------

def _rendered_zh(t: Path) -> None:
    """A topic whose Mandarin text and subtitles came back two minutes ago, checked and rendered
    just now: the step records are written by hand, as status reads them. They are left at the
    current time so the theme's files (as new as the checkout, in CI) are older than them."""
    from .conftest import age
    from bcn.tree import Topic
    (t / "topic.zh.md").write_text((t / "topic.md").read_text().replace("lang: en", "lang: zh"))
    (t / "edit").mkdir(exist_ok=True)
    for name in ("master.srt", "master.zh.srt"):
        (t / "edit" / name).write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n")
    top = Topic(t.parents[2], "KV7015", "U01", "T01")
    n = (t / "topic.md").read_text().count("\n# Slide")
    top.slides_dir("zh").mkdir(parents=True)
    for i in range(1, n + 1):
        (top.slides_dir("zh") / top.slide_name(i, "zh")).write_bytes(_PNG)
    for f in [p for p in t.rglob("*") if p.is_file()] + [t.parents[2] / "programme.toml"]:
        age(f, 120)
    for step in ("validate", "subtitles", "render"):
        top.step_file(step, "zh").write_text(json.dumps({"ok": True, "results": [{}], "diagnostics": []}))


def test_mandarin_is_not_rendered_while_a_slide_image_is_still_english(tree, capsys):
    from .conftest import age
    t = tree / "KV7015/U01/T01"
    (t / "assets").mkdir()
    (t / "assets/photo.png").write_bytes(_PNG)
    (t / "topic.md").write_text((t / "topic.md").read_text().replace("# Slide 3 heading\n", "# Slide 3 heading\n\n![A photo](assets/photo.png)\n"))
    _rendered_zh(t)
    code, env = bcn(capsys, "status", str(t))
    zh = env["results"][0]["zh"]
    assert zh["stage"] == "parity_checked" and zh["next"] == "translate_images", "rendered, but the photo is still the English one"

    # The image arrives after the render: the render is out of date until it runs again.
    (t / "assets/photo.zh.png").write_bytes(_PNG)
    age(t / "assets/photo.zh.png", -60)   # a minute after the render, whatever the clock's resolution
    code, env = bcn(capsys, "status", str(t))
    zh = env["results"][0]["zh"]
    assert zh["next"] == "render" and zh["steps"]["render"]["fresh"] is False

    age(t / "assets/photo.zh.png", 90)   # as if it had been there before the render ran
    code, env = bcn(capsys, "status", str(t))
    zh = env["results"][0]["zh"]
    assert zh["stage"] == "rendered" and zh["next"] == "compose"


def test_a_diagram_of_figures_only_needs_no_mandarin_version(tree):
    from bcn.tree import Topic
    t = tree / "KV7015/U01/T01"
    (t / "assets").mkdir()
    (t / "assets/axis.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><text x="1" y="1">35</text></svg>')
    (t / "assets/photo.png").write_bytes(_PNG)
    (t / "topic.md").write_text((t / "topic.md").read_text().replace(
        "# Slide 3 heading\n", "# Slide 3 heading\n\n![Axis](assets/axis.svg)\n\n![A photo](assets/photo.png)\n"))
    top = Topic(t.parents[2], "KV7015", "U01", "T01")
    assert not top.image_needs_translation("assets/axis.svg")
    assert top.images_missing("zh") == ["assets/photo.png"]
