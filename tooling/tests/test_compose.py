"""bcn compose: the delivered video (full mode, default) and the checking draft (--draft),
and how package depends on it.
"""

from __future__ import annotations

import json

import pytest

from bcn import srt, tools
from bcn.commands.compose import _draft_dims
from bcn.config import load
from bcn.envelope import Fail
from bcn.markdown import parse
from bcn.media import probe
from bcn.tree import Topic

from .conftest import age, make_video
from .test_bumpers import _isolated_theme, _needs_tools
from .test_cli import bcn


def _write_programme(tree, default_layouts: list[str] | None = None, bumpers: bool = True) -> None:
    """programme.toml, by default with a programme-wide intro/outro in [bumpers]: a full
    compose refuses to run without bumpers, and a topic that hasn't run bcn bumpers uses these."""
    lines = ['[programme]', 'name = "test"']
    if bumpers:
        for kind in ("intro", "outro"):
            if not (tree / "bumpers" / f"{kind}.mp4").is_file():
                make_video(tree / "bumpers" / f"{kind}.mp4", 1)
        lines += ['', '[bumpers]', 'intro = "bumpers/intro.mp4"', 'outro = "bumpers/outro.mp4"']
    if default_layouts:
        lines += ['', '[compose]', 'default_layouts = [' + ', '.join(f'"{n}"' for n in default_layouts) + ']']
    (tree / "programme.toml").write_text("\n".join(lines) + "\n")
    from bcn import config
    config._cache.clear()


def _build_up_to_cues(tree, capsys, t: Topic, programme_bumpers: bool = True):
    """validate, render, then a real edited video and a matching SRT (same construction as
    test_cli.test_cues_end_to_end, one sentence per cue), so a genuine bcn cues run produces a
    high-confidence sheet. Everything compose needs, without re-testing the matching algorithm.
    programme_bumpers: give the programme a [bumpers] intro/outro (see _write_programme).
    """
    _needs_tools(tree)
    if programme_bumpers:
        _write_programme(tree)
    bcn(capsys, "validate", str(t.dir))
    code, env = bcn(capsys, "render", str(t.dir))
    assert code == 0, env["diagnostics"]

    p = parse(t.src("en"))
    blocks, time_ = [], 0.5
    for s in p.slides:
        for sentence in [x.strip() + "." for x in s.say_text.split(".") if x.strip()]:
            n = len(blocks) + 1
            dur = len(sentence.split()) / 2.5
            blocks.append(f"{n}\n00:{int(time_ // 60):02d}:{time_ % 60:06.3f} --> "
                          f"00:{int((time_ + dur) // 60):02d}:{(time_ + dur) % 60:06.3f}\n{sentence}\n")
            time_ += dur + 0.1
    srt_text = "\n".join(blocks).replace(".", ",", 0).replace(" --> ", " --> ")
    srt_text = srt_text.replace(".", ",").replace(",\n", ".\n")  # timecodes use commas, text keeps full stops
    (t.dir / "edit").mkdir(exist_ok=True)
    make_video(t.video, time_ + 2)
    t.srt("en").write_text(srt_text)
    # Comfortably older than validate's own output, however long validate + render (now two
    # Marp passes) + encoding the test video took on this machine.
    for f in (t.src("en"), t.video, t.srt("en")):
        age(f, 300)
    code, env = bcn(capsys, "cues", str(t.dir))
    assert code == 0, env["diagnostics"]
    code, env = bcn(capsys, "subtitles", str(t.dir))
    assert code == 0, env["diagnostics"]


def _with_bumpers(tree, capsys, t: Topic) -> None:
    _isolated_theme(tree)
    code, env = bcn(capsys, "bumpers", str(t.dir))
    assert code == 0, env["diagnostics"]


def test_compose_full_mode_delivery_quality(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert r["mode"] == "full" and r["subtitles"] == "sidecar"
    assert t.composed("en").is_file() and t.composed("en").stat().st_size > 0
    assert t.composed_srt("en").is_file()
    assert not t.draft("en").is_file(), "full mode writes composed.mp4, never draft.mp4"

    info = tools.locate(load(tree))
    v = probe(info, t.composed("en"))
    cfg = load(tree)
    widescreen = cfg["compose"]["layouts"]["widescreen"]
    assert (v.width, v.height) == (widescreen["width"], widescreen["height"])
    assert abs(v.fps - cfg["delivery"]["fps"]) < 0.5

    # The programme's [bumpers] intro is joined on, so the sidecar is shifted by its length.
    assert r["bumpers"] == ["intro", "outro"] and r["body_offset"] > 0


def test_compose_sidecar_shifted_by_intro_duration(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert r["bumpers"] == ["intro", "outro"]
    assert r["body_offset"] > 0

    info = tools.locate(load(tree))
    intro = probe(info, t.bumper("intro", "en"))
    assert abs(r["body_offset"] - intro.duration) < 0.05

    original = srt.parse_file(t.srt("en"))
    shifted = srt.parse_file(t.composed_srt("en"))
    assert len(shifted) == len(original)
    for o, s in zip(original, shifted):
        assert abs(s.start - (o.start + r["body_offset"])) < 0.01
        assert abs(s.end - (o.end + r["body_offset"])) < 0.01
        assert s.text == o.text  # only the timing moves

    # edit/master.srt itself is never touched.
    assert srt.parse_file(t.srt("en")) == original

    composed = probe(info, t.composed("en"))
    assert composed.duration > intro.duration  # intro + body + outro, joined


def test_compose_draft_mode_unchanged_behaviour(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--draft")
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert r["mode"] == "draft" and r["subtitles"] == "burned"
    assert t.draft("en").is_file()
    assert not t.composed("en").is_file() and not t.composed_srt("en").is_file()

    info = tools.locate(load(tree))
    v = probe(info, t.draft("en"))
    widescreen = load(tree)["compose"]["layouts"]["widescreen"]
    want = _draft_dims(widescreen["width"], widescreen["height"])
    assert (v.width, v.height) == want


def test_compose_burn_subtitles_in_full_mode_skips_sidecar(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--burn-subtitles")
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert r["mode"] == "full" and r["subtitles"] == "burned"
    assert t.composed("en").is_file()
    assert not t.composed_srt("en").is_file()


def test_package_requires_full_compose(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)

    # No compose yet.
    code, env = bcn(capsys, "package", str(t.dir))
    assert code != 0 and env["diagnostics"][0]["code"] == "STEP_PREREQUISITE"

    # A --draft compose exists but is never delivered.
    bcn(capsys, "compose", str(t.dir), "--draft")
    code, env = bcn(capsys, "package", str(t.dir))
    assert code != 0
    assert any(d["code"] == "STEP_PREREQUISITE" and "draft" in d["message"] for d in env["diagnostics"])

    # A full compose unblocks it.
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, env["diagnostics"]
    code, env = bcn(capsys, "package", str(t.dir))
    assert code == 0, env["diagnostics"]
    assert (t.out / f"{t.id}.mp4").is_file()
    assert (t.out / f"{t.id}.en.srt").is_file()
    manifest = json.loads(t.manifest("en").read_text())
    assert manifest["body_offset"] > 0
    assert "transcode" not in manifest and "transcoded" not in env["results"][0]

    delivered = srt.parse_file(t.out / f"{t.id}.en.srt")
    composed_sidecar = srt.parse_file(t.composed_srt("en"))
    assert [(c.start, c.end) for c in delivered] == [(c.start, c.end) for c in composed_sidecar]


def test_package_delivers_composed_bumpers_and_offset(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    bcn(capsys, "compose", str(t.dir))
    code, env = bcn(capsys, "package", str(t.dir))
    assert code == 0, env["diagnostics"]
    manifest = json.loads(t.manifest("en").read_text())
    assert manifest["body_offset"] > 0
    assert sorted(manifest["bumpers_composited"]) == ["intro", "outro"]
    # Bumpers are still delivered as their own files too, beside the merged composed video.
    names = {f["name"] for f in manifest["files"]}
    assert f"{t.id}.intro.en.mp4" in names and f"{t.id}.outro.en.mp4" in names
    assert (t.out / f"{t.id}.intro.en.mp4").is_file()


def test_status_next_is_compose_before_package(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["next"] == "compose"

    bcn(capsys, "compose", str(t.dir))
    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["next"] == "package"

    # A later touch of a compose input that cues does not itself depend on (the cue sheet
    # cues produces, which compose consumes) leaves compose's result older than its input,
    # without disturbing cues: status sends you back to compose specifically, not further up.
    for p in (t.composed("en"), t.composed_srt("en"), t.step_file("compose", "en")):
        age(p, 60)
    t.cues_csv.touch()
    _, env = bcn(capsys, "status", str(t.dir))
    rows = {a["key"]: a for a in env["results"][0]["artifacts"]}
    assert rows["build/composed.mp4"]["stale"] is True
    assert env["results"][0]["en"]["next"] == "compose"


def test_status_next_is_compose_for_draft_only(tree, capsys):
    """A --draft compose satisfies nothing about delivery: status must not treat it as done."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    bcn(capsys, "compose", str(t.dir), "--draft")
    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["next"] == "compose"


def test_compose_multiple_layouts_in_one_run(tree, capsys):
    """Selecting more than one layout builds each its own file, at its own resolution, but
    writes exactly one shared sidecar SRT (layout-independent: it's just shifted text).
    status only shows rows for layouts the programme declares active, so vertical_stacked and
    vertical_inset are added to [compose].default_layouts here first."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _write_programme(tree, ["widescreen", "vertical_stacked", "vertical_inset"])
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "widescreen", "--layout", "vertical_stacked")
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    names = {lo["name"] for lo in r["layouts"]}
    assert names == {"widescreen", "vertical_stacked"}

    cfg = load(tree)
    info = tools.locate(cfg)
    wide = probe(info, t.composed("en", "widescreen"))
    vert = probe(info, t.composed("en", "vertical_stacked"))
    ws, vs = cfg["compose"]["layouts"]["widescreen"], cfg["compose"]["layouts"]["vertical_stacked"]
    assert (wide.width, wide.height) == (ws["width"], ws["height"])
    assert (vert.width, vert.height) == (vs["width"], vs["height"])
    assert vert.height > vert.width, "vertical_stacked must be portrait"

    # Every selected layout's file shows up in status, not just the default's — this is what
    # the UI's Artefacts table (and its "Verify files" check) reads from.
    _, env = bcn(capsys, "status", str(t.dir))
    rows = {a["key"]: a for a in env["results"][0]["artifacts"]}
    assert rows["build/composed.vertical_stacked.mp4"]["exists"] is True
    assert rows["build/composed.vertical_inset.mp4"]["exists"] is False  # configured, never composed

    # One sidecar, shared by both layouts' delivery.
    assert t.composed_srt("en").is_file()
    assert not (t.build / "subtitles" / f"{t.id}.en.vertical_stacked.delivery.srt").exists()


def test_compose_full_bleed_inset_arrangement(tree, capsys):
    """vertical_inset: the presenter fills the frame; the slide is the small inset box."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_inset")
    assert code == 0, env["diagnostics"]
    r = env["results"][0]["layouts"][0]
    assert r["name"] == "vertical_inset" and r["arrangement"] == "full_bleed_inset"

    cfg = load(tree)
    info = tools.locate(cfg)
    v = probe(info, t.composed("en", "vertical_inset"))
    layout = cfg["compose"]["layouts"]["vertical_inset"]
    assert (v.width, v.height) == (layout["width"], layout["height"])
    assert v.height > v.width


def test_compose_full_bleed_text_arrangement(tree, capsys):
    """vertical_text: the presenter fills the frame; each slide's own text (no image, no
    background panel) is overlaid, centred, instead of the rendered slide at all. Selected
    alone (no other layout), so this also exercises the case where bcn render's pre-rendered
    slide PNGs are never needed at all for this run."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_text")
    assert code == 0, env["diagnostics"]
    r = env["results"][0]["layouts"][0]
    assert r["name"] == "vertical_text" and r["arrangement"] == "full_bleed_text"

    cfg = load(tree)
    info = tools.locate(cfg)
    v = probe(info, t.composed("en", "vertical_text"))
    layout = cfg["compose"]["layouts"]["vertical_text"]
    assert (v.width, v.height) == (layout["width"], layout["height"])
    assert v.height > v.width
    assert v.duration > 0


def test_vertical_layout_uses_its_own_bumper_resolution(tree, capsys):
    """A vertical layout picks the bumper variant built at its own frame size (bcn bumpers'
    per-size render), not the widescreen one stretched/letterboxed to fit — confirmed here by
    there being no COMPOSE_BUMPER fallback diagnostic (that fires when no matching bumper is
    found) and the delivered intro/outro both being reported as used. bcn bumpers only builds a
    vertical variant for a layout the programme actually declares active, so vertical_stacked
    is added to [compose].default_layouts here first."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _write_programme(tree, ["widescreen", "vertical_stacked"])
    _with_bumpers(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_stacked")
    assert code == 0, env["diagnostics"]
    assert "COMPOSE_BUMPER" not in [d["code"] for d in env["diagnostics"]], env["diagnostics"]
    r = env["results"][0]
    assert r["bumpers"] == ["intro", "outro"]
    assert r["body_offset"] > 0

    info = tools.locate(load(tree))
    cfg = load(tree)
    vs = cfg["compose"]["layouts"]["vertical_stacked"]
    vintro = probe(info, t.bumper("intro", "en", "1080x1920"))
    assert (vintro.width, vintro.height) == (vs["width"], vs["height"])


def _errors(env) -> list[dict]:
    return [d for d in env["diagnostics"] if d["level"] == "error"]


def test_full_compose_refuses_without_bumpers(tree, capsys):
    """A delivered video without an intro and outro is no use: with no topic bumpers and no
    [bumpers] in programme.toml, a full compose refuses, and --no-bumpers is drafts only."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t, programme_bumpers=False)
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code != 0
    assert {d["code"] for d in _errors(env)} == {"STEP_PREREQUISITE"}
    assert all("[bumpers]" in d["message"] for d in _errors(env))
    assert not t.composed("en").is_file()

    code, env = bcn(capsys, "compose", str(t.dir), "--no-bumpers")
    assert code != 0 and _errors(env)[0]["code"] == "USAGE"


def test_full_compose_refuses_stale_bumpers(tree, capsys):
    """Retitling the script after bcn bumpers ran leaves the intro's title out of date: a full
    compose must not quietly drop it (or fall back to [bumpers]) and deliver anyway."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    for kind in ("intro", "outro"):
        age(t.bumper(kind, "en"), 600)
    src = t.src("en")
    src.write_text(src.read_text().replace("A topic title", "A new title"))
    age(src, 300)  # newer than the bumpers, older than the cue sheet
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code != 0
    errors = _errors(env)
    assert {d["file"] for d in errors} == {str(t.bumper(k, "en").relative_to(t.dir)) for k in ("intro", "outro")}, errors
    assert all(d["code"] == "STEP_PREREQUISITE" and "older than" in d["message"] for d in errors)
    assert not t.composed("en").is_file()


def test_full_compose_keeps_bumpers_after_an_untitled_edit(tree, capsys):
    """An edit that leaves the title alone (a slide, an image) leaves the bumpers current, as
    the topic page and bcn bumpers show them: compose uses them rather than refusing."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    for kind in ("intro", "outro"):
        age(t.bumper(kind, "en"), 600)
    src = t.src("en")
    src.write_text(src.read_text() + "\n<!-- a slide edit -->\n")
    age(src, 300)  # newer than the bumpers, older than the cue sheet
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, _errors(env)
    assert t.composed("en").is_file()


def test_full_compose_refuses_missing_bumper_size(tree, capsys):
    """Bumpers made before a vertical layout was added have no 1080x1920 variant: a full
    compose at that size refuses rather than falling back to [bumpers] or none."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    assert not t.bumper("intro", "en", "1080x1920").is_file()
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_stacked")
    assert code != 0
    errors = _errors(env)
    assert {d["file"] for d in errors} == {str(t.bumper(k, "en", "1080x1920").relative_to(t.dir)) for k in ("intro", "outro")}, errors


def test_draft_compose_warns_on_missing_bumper_size(tree, capsys):
    """A draft goes ahead without the missing size's bumpers, with a warning for each."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_stacked", "--draft")
    assert code == 0, env["diagnostics"]
    warned = [d for d in env["diagnostics"] if d["code"] == "COMPOSE_BUMPER"]
    assert len(warned) == 2 and all(d["level"] == "warn" for d in warned), warned


def test_draft_compose_without_any_bumpers_is_quiet(tree, capsys):
    """A topic with no bumpers of its own and none in programme.toml drafts without a word."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t, programme_bumpers=False)
    code, env = bcn(capsys, "compose", str(t.dir), "--draft")
    assert code == 0, env["diagnostics"]
    assert "COMPOSE_BUMPER" not in [d["code"] for d in env["diagnostics"]], env["diagnostics"]


def test_rebuilt_bumpers_make_compose_stale(tree, capsys):
    """compose's result counts its bumper clips as inputs, so rebuilding them sends status back
    to compose."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _with_bumpers(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, env["diagnostics"]
    for p in (t.composed("en"), t.composed_srt("en"), t.step_file("compose", "en")):
        age(p, 60)
    t.bumper("intro", "en").touch()
    _, env = bcn(capsys, "status", str(t.dir))
    assert env["results"][0]["en"]["steps"]["compose"]["fresh"] is False


def test_compose_unknown_layout_fails(tree, capsys):
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "square")
    assert code != 0
    assert env["diagnostics"][0]["code"] == "CONFIG_INVALID"


def test_default_layouts_must_name_real_layouts(tree, capsys):
    """[compose].default_layouts is validated at config load time, not just when bcn compose
    happens to run: it is now also read directly by bcn bumpers and package, which would
    otherwise hit a raw KeyError on a typo instead of a clean diagnostic."""
    (tree / "programme.toml").write_text(
        '[programme]\nname = "test"\n\n[compose]\ndefault_layouts = ["widescreen", "square"]\n')
    from bcn import config
    config._cache.clear()
    with pytest.raises(Fail, match="square"):
        load(tree)


def test_package_delivers_extra_layouts_and_excludes_stale_ones(tree, capsys):
    """package only ever considers delivering a layout the programme declares active
    ([compose].default_layouts), not every style sitting in the [compose.layouts] catalog."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    _write_programme(tree, ["widescreen", "vertical_stacked"])
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "widescreen", "--layout", "vertical_stacked")
    assert code == 0, env["diagnostics"]
    # vertical_inset was never composed, so it's simply absent, not stale.
    code, env = bcn(capsys, "package", str(t.dir))
    assert code == 0, env["diagnostics"]
    manifest = json.loads(t.manifest("en").read_text())
    names = {lo["name"] for lo in manifest["layouts"]}
    assert names == {"widescreen", "vertical_stacked"}
    assert (t.out / f"{t.id}.mp4").is_file()
    assert (t.out / f"{t.id}.vertical_stacked.mp4").is_file()

    # Staling the extra layout's file (without touching the default layout's) excludes it
    # from the next package with a diagnostic, instead of failing the whole package.
    age(t.composed("en", "vertical_stacked"), 120)
    code, env = bcn(capsys, "package", str(t.dir), "--force")
    assert code == 0, env["diagnostics"]
    manifest = json.loads(t.manifest("en").read_text())
    names = {lo["name"] for lo in manifest["layouts"]}
    assert names == {"widescreen"}
    assert any(d["code"] == "PACKAGE_STALE_LAYOUT" for d in env["diagnostics"])


def test_package_ignores_catalog_layouts_that_are_not_active(tree, capsys):
    """A layout present in the [compose.layouts] catalog but absent from
    [compose].default_layouts is never delivered, even if it was manually composed once via
    --layout."""
    t = Topic(tree, "KV7015", "U01", "T01")
    _build_up_to_cues(tree, capsys, t)
    # default_layouts stays the default (["widescreen"] only); vertical_inset is composed
    # anyway via the CLI's explicit --layout override, which still works ad hoc.
    code, env = bcn(capsys, "compose", str(t.dir), "--layout", "vertical_inset")
    assert code == 0, env["diagnostics"]
    code, env = bcn(capsys, "compose", str(t.dir))
    assert code == 0, env["diagnostics"]
    code, env = bcn(capsys, "package", str(t.dir))
    assert code == 0, env["diagnostics"]
    manifest = json.loads(t.manifest("en").read_text())
    names = {lo["name"] for lo in manifest["layouts"]}
    assert names == {"widescreen"}
    assert not (t.out / f"{t.id}.vertical_inset.mp4").is_file()
