"""bcn transfer: a one-shot, stateless whole-tree export/import (no live shared folder)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from bcn.cli import main

from .conftest import age, topic_md


def bcn(capsys, *args):
    code = main([*args, "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def _names(zpath: Path) -> set[str]:
    with zipfile.ZipFile(zpath) as z:
        return set(z.namelist())


def test_export_flat_names_every_content_type(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export")
    assert code == 0, env["diagnostics"]
    zpath = tree / env["zip"]
    names = _names(zpath)
    assert names == {"KV7015-U01-T01.md", "KV7015-U01-activity.md", "KV7015-course-map.md", "manifest.json"}


def test_export_nested_layout(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--nested")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert names == {"KV7015/U01/T01/topic.md", "KV7015/U01/activity.md", "KV7015/course-map.md", "manifest.json"}


def test_export_slides_includes_narration_stripped_markdown_flat(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--slides")
    assert code == 0, env["diagnostics"]
    zpath = tree / env["zip"]
    names = _names(zpath)
    # Both topic.md (with narration) and the stripped slides version are present, under
    # distinct names, so neither one overwrites the other in the zip.
    assert "KV7015-U01-T01.md" in names
    assert "KV7015-U01-T01.slides.md" in names
    with zipfile.ZipFile(zpath) as z:
        stripped = z.read("KV7015-U01-T01.slides.md").decode("utf-8")
    assert "Say:" not in stripped
    assert "Slide 1 heading" in stripped
    assert "Point one" in stripped


def test_export_slides_nested_layout(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--slides", "--nested")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "KV7015/U01/T01/topic.md" in names
    assert "KV7015/U01/T01/slides.md" in names


def test_export_without_slides_flag_omits_it(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert not any(n.endswith("slides.md") for n in names)


def test_export_unit_scope_excludes_other_units_and_course_map(tree, capsys):
    (tree / "KV7015" / "U02").mkdir(parents=True)
    (tree / "KV7015" / "U02" / "activity.md").write_text("# U02 Activity\n")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015" / "U01"), "--export")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    # Scoped to U01: no course-map.md (module-level) and no U02 activity.
    assert names == {"KV7015-U01-T01.md", "KV7015-U01-activity.md", "manifest.json"}


def test_export_includes_a_translated_activity(tree, capsys):
    (tree / "KV7015" / "U01" / "activity.zh.md").write_text("# U01 活动\n\n## Task\n\n做吧。\n\n## Outcomes\n\nLO1\n")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "KV7015-U01-activity.zh.md" in names


def test_export_nothing_in_scope(tree, capsys):
    (tree / "KV7015" / "U02").mkdir(parents=True)
    code, env = bcn(capsys, "transfer", str(tree / "KV7015" / "U02"), "--export")
    assert code == 1
    assert any(d["code"] == "XFER_NOTHING_TO_EXPORT" for d in env["diagnostics"])


def test_import_flat_zip_places_files(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02", title="Another"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    result = next(r for r in env["results"] if r["topic"] == "KV7015-U01-T02.md")
    assert result["action"] == "written"
    assert (tree / "KV7015" / "U01" / "T02" / "topic.md").read_text() == topic_md("KV7015-U01-T02", title="Another")


def test_import_nested_zip_places_files(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015/U01/T02/topic.md", topic_md("KV7015-U01-T02", title="Another"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    assert (tree / "KV7015" / "U01" / "T02" / "topic.md").is_file()


def test_import_unchanged_round_trip(tree, tmp_path, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export")
    zpath = tree / env["zip"]
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    actions = {r["action"] for r in env["results"]}
    assert actions == {"unchanged"}


def test_import_never_overwrites_a_differing_file(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T01.md", topic_md(say=False))  # different content, same topic
    before = (tree / "KV7015" / "U01" / "T01" / "topic.md").read_text()
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "KV7015-U01-T01.md")
    assert result["action"] == "exists_differs"
    assert "diff" in result
    assert (tree / "KV7015" / "U01" / "T01" / "topic.md").read_text() == before, "the file on disk must never change"


def test_import_unrecognized_file_is_reported_not_placed(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("some-random-file.docx", "not a real docx")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "some-random-file.docx")
    assert result["action"] == "unrecognized"
    assert not (tree / "some-random-file.docx").exists()


def test_import_out_of_scope_file_is_refused(tree, tmp_path, capsys):
    (tree / "KV7015" / "U02").mkdir(parents=True)
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U02-T01.md", topic_md("KV7015-U02-T01"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015" / "U01"), "--import", str(zpath))
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "KV7015-U02-T01.md")
    assert result["action"] == "refused"
    assert not (tree / "KV7015" / "U02" / "T01" / "topic.md").exists()


def test_import_dry_run_writes_nothing(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02", title="Another"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath), "--dry-run")
    assert code == 0, env["diagnostics"]
    result = next(r for r in env["results"] if r["topic"] == "KV7015-U01-T02.md")
    assert result["action"] == "would_write"
    assert not (tree / "KV7015" / "U01" / "T02" / "topic.md").exists()


def test_media_export_round_trips_through_import(tree, capsys):
    # PUSH_NAMES previously had no rule for edit/master.mp4, so local_to_remote() fell back
    # to a name with no module prefix that _module_of() could never parse back on import —
    # the media file silently never round-tripped. Covers the fix in bcn/sync.py.
    (tree / "KV7015" / "U01" / "T01" / "edit").mkdir(parents=True)
    (tree / "KV7015" / "U01" / "T01" / "edit" / "master.mp4").write_bytes(b"not a real video")
    code, export_env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--media")
    assert code == 0, export_env["diagnostics"]
    zpath = tree / export_env["zip"]
    names = _names(zpath)
    assert "KV7015-U01-T01.mp4" in names

    other = tree.parent / "restore"
    other.mkdir()
    (other / "programme.toml").write_text('[programme]\nname = "restored"\n')
    (other / "KV7015").mkdir()
    code, import_env = bcn(capsys, "transfer", str(other), "--import", str(zpath))
    assert code == 0, import_env["diagnostics"]
    result = next(r for r in import_env["results"] if r["topic"] == "KV7015-U01-T01.mp4")
    assert result["action"] == "written"
    assert (other / "KV7015" / "U01" / "T01" / "edit" / "master.mp4").read_bytes() == b"not a real video"


def test_shared_assets_folder_with_prefixed_filenames_is_recognized(tree, tmp_path, capsys):
    # A real-world convention: one assets/ folder at the top of the batch, each file
    # prefixed with its own topic id, rather than bcn's own per-topic assets/ folder
    # naming. "assets" is coincidentally 6 characters, the same length as a module code
    # (KV7015), which used to make _module_of() misdetect it as one and refuse the file
    # as unrecognized.
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("assets/KV7015-U01-T01-fig-01.png", b"figure bytes")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    result = next(r for r in env["results"] if r["topic"] == "assets/KV7015-U01-T01-fig-01.png")
    assert result["action"] == "written"
    assert (tree / "KV7015" / "U01" / "T01" / "assets" / "fig-01.png").read_bytes() == b"figure bytes"


def test_full_export_requires_root_scope(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--full")
    assert code == 2
    assert any(d["code"] == "USAGE" for d in env["diagnostics"])


def test_full_export_includes_programme_toml_and_media(tree, capsys):
    code, env = bcn(capsys, "transfer", str(tree), "--export", "--full")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "programme.toml" in names
    assert "KV7015-U01-T01.md" in names
    assert "KV7015-course-map.md" in names


def test_full_export_includes_custom_theme(tree, capsys):
    theme = tree / "themes" / "custom"
    (theme / "fonts").mkdir(parents=True)
    (theme / "theme.toml").write_text('css = "x.css"\n')
    (theme / "fonts" / "Face.otf").write_bytes(b"not a real font")
    code, env = bcn(capsys, "transfer", str(tree), "--export", "--full")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "themes/custom/theme.toml" in names
    assert "themes/custom/fonts/Face.otf" in names


def test_full_import_onto_existing_programme_protects_programme_toml(tree, tmp_path, capsys):
    # Importing a --full backup onto an already-configured programme (no --init) must not
    # silently clobber its real programme.toml -- same never-overwrite-a-difference rule
    # as any other file. themes/custom/, having no file there yet, still gets written.
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("programme.toml", '[programme]\nname = "restored"\n')
        z.writestr("themes/custom/theme.toml", 'css = "x.css"\n')
    before = (tree / "programme.toml").read_text()
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--full")
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "programme.toml")
    assert result["action"] == "exists_differs"
    assert (tree / "programme.toml").read_text() == before
    assert (tree / "themes" / "custom" / "theme.toml").read_text() == 'css = "x.css"\n'


def test_full_import_init_bootstraps_a_fresh_root(tmp_path, capsys):
    # A genuinely empty disaster-recovery target: no programme.toml exists at all yet, so
    # resolve() would otherwise fail with ROOT_NOT_FOUND before --full's own files are ever
    # read. --init creates the root and a placeholder programme.toml first (same idea as
    # `bcn sync --init`), then --full's real programme.toml overwrites that placeholder.
    root = tmp_path / "fresh-root"
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("programme.toml", '[programme]\nname = "restored"\n')
        z.writestr("KV7015-course-map.md", "# KV7015 Test module\n")
    code, env = bcn(capsys, "transfer", str(root), "--import", str(zpath), "--full", "--init")
    assert code == 0, env["diagnostics"]
    assert (root / "programme.toml").read_text() == '[programme]\nname = "restored"\n'
    assert (root / "KV7015" / "course-map.md").read_text() == "# KV7015 Test module\n"


def test_init_requires_full_import(tmp_path, capsys):
    root = tmp_path / "fresh-root"
    code, env = bcn(capsys, "transfer", str(root), "--export", "--init")
    assert code == 2
    assert any(d["code"] == "USAGE" for d in env["diagnostics"])


def test_init_does_not_clobber_an_existing_root(tree, tmp_path, capsys):
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("programme.toml", '[programme]\nname = "restored"\n')
    before = (tree / "programme.toml").read_text()
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--full", "--init")
    # --init found an existing programme.toml and left it alone (not a placeholder it just
    # created), so it is protected exactly like any --full import onto an existing
    # programme: the real content differs, so it is refused rather than overwritten.
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "programme.toml")
    assert result["action"] == "exists_differs"
    assert (tree / "programme.toml").read_text() == before


def test_import_refuses_full_extras_without_full_flag(tree, tmp_path, capsys):
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("programme.toml", '[programme]\nname = "attacker"\n')
    before = (tree / "programme.toml").read_text()
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath))
    assert code == 1
    result = next(r for r in env["results"] if r["topic"] == "programme.toml")
    assert result["action"] == "refused"
    assert (tree / "programme.toml").read_text() == before


def test_full_import_requires_root_scope(tree, tmp_path, capsys):
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath), "--full")
    assert code == 2
    assert any(d["code"] == "USAGE" for d in env["diagnostics"])


def test_full_round_trip_is_unchanged(tree, capsys):
    (tree / "themes" / "custom").mkdir(parents=True)
    (tree / "themes" / "custom" / "theme.toml").write_text('css = "x.css"\n')
    code, env = bcn(capsys, "transfer", str(tree), "--export", "--full")
    zpath = tree / env["zip"]
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--full")
    assert code == 0, env["diagnostics"]
    actions = {r["action"] for r in env["results"]}
    assert actions == {"unchanged"}


def test_full_round_trip_carries_pipeline_state(tree, tmp_path, capsys):
    topic = tree / "KV7015" / "U01" / "T01"
    (topic / "build").mkdir(parents=True)
    (topic / "out").mkdir(parents=True)
    (topic / "review.json").write_text('{"decisions": []}')
    (topic / "translation.json").write_text('{"status": "sent"}')
    (topic / "build" / "validate.json").write_text('{"ok": true}')
    (topic / "build" / "cues.csv").write_text("slide,time\n1,0\n")
    (topic / "out" / "manifest.json").write_text('{"files": []}')
    (tree / "sync-state.json").write_text('{"files": {}}')
    code, env = bcn(capsys, "transfer", str(tree), "--export", "--full")
    assert code == 0, env["diagnostics"]
    zpath = tree / env["zip"]
    names = _names(zpath)
    assert "state/KV7015/U01/T01/review.json" in names
    assert "state/KV7015/U01/T01/build/validate.json" in names
    assert "state/sync-state.json" in names

    root = tmp_path / "fresh"
    code, env = bcn(capsys, "transfer", str(root), "--import", str(zpath), "--full", "--init")
    assert code == 0, env["diagnostics"]
    assert (root / "KV7015" / "U01" / "T01" / "review.json").read_text() == '{"decisions": []}'
    assert (root / "KV7015" / "U01" / "T01" / "translation.json").read_text() == '{"status": "sent"}'
    assert (root / "KV7015" / "U01" / "T01" / "build" / "validate.json").is_file()
    assert (root / "KV7015" / "U01" / "T01" / "build" / "cues.csv").is_file()
    assert (root / "sync-state.json").read_text() == '{"files": {}}'


def test_a_backup_is_recognised_by_its_contents_and_refuses_unsafe_paths(tree, tmp_path, capsys):
    """state/ entries mark a full backup: at the programme root it restores without --full;
    a path that would escape the tree is still refused."""
    zpath = tmp_path / "backup.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("state/KV7015/U01/T01/build/validate.json", "{}")
        z.writestr("state/KV7015/../../escape.json", "{}")
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath))
    actions = {r["topic"]: r["action"] for r in env["results"]}
    assert actions["state/KV7015/U01/T01/build/validate.json"] == "written"
    assert not any(k.endswith("escape.json") and v == "written" for k, v in actions.items())
    assert (tree / "KV7015" / "U01" / "T01" / "build" / "validate.json").exists()
    assert not (tree.parent / "escape.json").exists()


def test_backup_state_is_refused_below_the_programme_root(tree, tmp_path, capsys):
    zpath = tmp_path / "backup.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("state/KV7015/U01/T01/build/validate.json", "{}")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 1
    assert {r["topic"]: r["action"] for r in env["results"]}["state/KV7015/U01/T01/build/validate.json"] == "refused"
    assert not (tree / "KV7015" / "U01" / "T01" / "build" / "validate.json").exists()


def test_full_restore_replaces_placeholder_programme_toml_on_empty_root(tmp_path, capsys):
    root = tmp_path / "shipped-default"
    root.mkdir()
    (root / "programme.toml").write_text('[programme]\nname = "New Beacon programme"\ntheme = "default"\n')
    zpath = tmp_path / "full.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("programme.toml", '[programme]\nname = "restored"\n')
    code, env = bcn(capsys, "transfer", str(root), "--import", str(zpath), "--full")
    assert code == 0, env["diagnostics"]
    assert (root / "programme.toml").read_text() == '[programme]\nname = "restored"\n'


def _topic_dir(tree: Path) -> Path:
    return tree / "KV7015" / "U01" / "T01"


def test_single_video_file_imports_into_its_topic(tree, tmp_path, capsys):
    staged = tmp_path / "KV7015-U01-T01.mp4"
    staged.write_bytes(b"first cut")
    code, env = bcn(capsys, "transfer", str(_topic_dir(tree)), "--import", str(staged))
    assert code == 0, env["diagnostics"]
    assert (_topic_dir(tree) / "edit" / "master.mp4").read_bytes() == b"first cut"


def test_single_subtitle_files_map_to_english_and_mandarin(tree, tmp_path, capsys):
    en = tmp_path / "KV7015-U01-T01.srt"
    en.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello.\n")
    zh = tmp_path / "KV7015-U01-T01.zh.srt"
    zh.write_text("1\n00:00:00,000 --> 00:00:02,000\n你好。\n")
    for path in (en, zh):
        code, env = bcn(capsys, "transfer", str(_topic_dir(tree)), "--import", str(path))
        assert code == 0, env["diagnostics"]
    assert (_topic_dir(tree) / "edit" / "master.srt").read_text().startswith("1\n")
    assert "你好" in (_topic_dir(tree) / "edit" / "master.zh.srt").read_text()


def test_differing_video_is_refused_without_replace(tree, tmp_path, capsys):
    (_topic_dir(tree) / "edit").mkdir()
    (_topic_dir(tree) / "edit" / "master.mp4").write_bytes(b"first cut")
    staged = tmp_path / "KV7015-U01-T01.mp4"
    staged.write_bytes(b"re-cut")
    code, env = bcn(capsys, "transfer", str(_topic_dir(tree)), "--import", str(staged))
    assert code == 1
    assert next(r for r in env["results"] if r["topic"] == "KV7015-U01-T01.mp4")["action"] == "exists_differs"
    assert (_topic_dir(tree) / "edit" / "master.mp4").read_bytes() == b"first cut"


def test_replace_overwrites_a_differing_video(tree, tmp_path, capsys):
    (_topic_dir(tree) / "edit").mkdir()
    (_topic_dir(tree) / "edit" / "master.mp4").write_bytes(b"first cut")
    staged = tmp_path / "KV7015-U01-T01.mp4"
    staged.write_bytes(b"re-cut")
    code, env = bcn(capsys, "transfer", str(_topic_dir(tree)), "--import", str(staged), "--replace")
    assert code == 0, env["diagnostics"]
    assert (_topic_dir(tree) / "edit" / "master.mp4").read_bytes() == b"re-cut"


def test_without_replace_differing_topic_content_is_refused(tree, tmp_path, capsys):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T01.md", topic_md(say=False))
    before = (_topic_dir(tree) / "topic.md").read_text()
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert code == 1
    assert next(r for r in env["results"] if r["topic"] == "KV7015-U01-T01.md")["action"] == "exists_differs"
    assert (_topic_dir(tree) / "topic.md").read_text() == before


def test_replace_overwrites_differing_topic_content_too(tree, tmp_path, capsys):
    # --replace is not just for edit/ media: a general re-import of corrected content
    # (the actual, more common case) must be able to overwrite topic.md as well.
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T01.md", topic_md(say=False))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath), "--replace")
    assert code == 0, env["diagnostics"]
    assert next(r for r in env["results"] if r["topic"] == "KV7015-U01-T01.md")["action"] == "written"
    assert (_topic_dir(tree) / "topic.md").read_text() == topic_md(say=False)


def test_single_file_with_unknown_name_is_not_placed(tree, tmp_path, capsys):
    staged = tmp_path / "final-cut.mp4"
    staged.write_bytes(b"x")
    code, env = bcn(capsys, "transfer", str(_topic_dir(tree)), "--import", str(staged))
    assert code == 1
    assert next(r for r in env["results"] if r["topic"] == "final-cut.mp4")["action"] == "unrecognized"
    assert not (_topic_dir(tree) / "edit").exists()


# --plan: the narrowest existing target an import lands under, from the file names alone.
# The UI aims the import job at this, so it only waits for jobs running on that part of the tree.

def _plan(capsys, tree, zpath):
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--plan")
    assert code == 0, env["diagnostics"]
    return env["scope"]


def _zip(tmp_path, *names):
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for n in names:
            z.writestr(n, "x")
    return zpath


def test_plan_single_topic_flat_and_nested(tree, tmp_path, capsys):
    assert _plan(capsys, tree, _zip(tmp_path, "KV7015-U01-T01.md")) == "KV7015/U01/T01"
    assert _plan(capsys, tree, _zip(tmp_path, "KV7015/U01/T01/topic.md")) == "KV7015/U01/T01"


def test_plan_new_topic_narrows_to_its_existing_unit(tree, tmp_path, capsys):
    # T02 does not exist yet, so the job cannot be aimed at it; its unit is the narrowest real target.
    assert _plan(capsys, tree, _zip(tmp_path, "KV7015-U01-T02.md")) == "KV7015/U01"


def test_plan_files_across_a_module_and_across_modules(tree, tmp_path, capsys):
    assert _plan(capsys, tree, _zip(tmp_path, "KV7015-U01-T01.md", "KV7015-course-map.md")) == "KV7015"
    assert _plan(capsys, tree, _zip(tmp_path, "KV7015-U01-T01.md", "KV7016-U01-T01.md")) == "."


def test_plan_ignores_files_that_would_never_be_placed(tree, tmp_path, capsys):
    # An unrecognised name or a manifest is not written anywhere, so must not widen the scope.
    zpath = _zip(tmp_path, "KV7015-U01-T01.md", "README.txt", "manifest.json", "programme.toml")
    assert _plan(capsys, tree, zpath) == "KV7015/U01/T01"


def test_plan_places_nothing(tree, tmp_path, capsys):
    _plan(capsys, tree, _zip(tmp_path, "KV7015-U01-T02.md"))
    assert not (tree / "KV7015" / "U01" / "T02").exists()


def _locks(capsys, tree, zpath):
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--plan")
    assert code == 0, env["diagnostics"]
    return env["locks"]


def test_plan_locks_new_topics_not_their_unit(tree, tmp_path, capsys):
    # The job runs on the unit (the topics don't exist yet) but holds only the topics it writes,
    # so a compose running on KV7015/U01/T01 doesn't hold it up.
    zpath = _zip(tmp_path, "KV7015-U01-T02.md", "KV7015/U01/T02/topic.zh.md", "KV7015-U01-T03.md", "README.txt")
    assert _plan(capsys, tree, zpath) == "KV7015/U01"
    assert _locks(capsys, tree, zpath) == ["KV7015/U01/T02", "KV7015/U01/T03"]


def test_plan_locks_a_module_file_by_its_own_path(tree, tmp_path, capsys):
    zpath = _zip(tmp_path, "KV7015-U01-T02.md", "KV7015-course-map.md", "KV7016-U01-T01.md")
    assert _plan(capsys, tree, zpath) == "."
    assert _locks(capsys, tree, zpath) == ["KV7015/U01/T02", "KV7015/course-map.md", "KV7016/U01/T01"]


def test_import_validates_only_the_topics_it_wrote(tree, tmp_path, capsys):
    # KV7015/U01/T01 is under the import's target but not in its locks: another job may be on it.
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02", title="Another"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015" / "U01"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    assert {v["topic"] for v in env["validated"]} == {"KV7015-U01-T02"}


def test_import_validates_only_topics_within_its_target(tree, tmp_path, capsys):
    # A sibling topic outside the import's target may be mid-write by another job; it must not be read.
    (tree / "KV7015" / "U02" / "T01").mkdir(parents=True)
    (tree / "KV7015" / "U02" / "T01" / "topic.md").write_text(topic_md("KV7015-U02-T01"))
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02", title="Another"))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015" / "U01"), "--import", str(zpath))
    assert code == 0, env["diagnostics"]
    validated = {v["topic"] for v in env["validated"]}
    assert "KV7015-U01-T02" in validated, "a topic the import just created is validated"
    assert "KV7015-U02-T01" not in validated


def test_export_handouts_includes_current_ones_and_says_which_are_missing(tree, capsys):
    """--handouts adds each topic's slides-and-narration PDF; a topic without a current one
    is left out with a warning rather than failing the export."""
    h = tree / "KV7015/U01/T01/build/handout.en.pdf"
    h.parent.mkdir(parents=True, exist_ok=True)
    h.write_bytes(b"%PDF-1.4 stand-in")  # newer than topic.md
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--handouts")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "KV7015-U01-T01.handout.en.pdf" in names
    missing = {d["topic"] for d in env["diagnostics"] if d["code"] == "XL_NO_HANDOUT"}
    assert "KV7015-U01-T01" not in missing
    assert [n for n in names if n.endswith(".handout.en.pdf")] == ["KV7015-U01-T01.handout.en.pdf"]

    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--handouts", "--nested")
    assert code == 0, env["diagnostics"]
    assert "KV7015/U01/T01/handout.en.pdf" in _names(tree / env["zip"])

    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export")
    assert not any(n.endswith("handout.en.pdf") for n in _names(tree / env["zip"]))


def test_export_handouts_sends_a_stale_one_named_as_outdated(tree, capsys):
    h = tree / "KV7015/U01/T01/build/handout.en.pdf"
    h.parent.mkdir(parents=True, exist_ok=True)
    h.write_bytes(b"%PDF-1.4 stand-in")
    age(h, 600)  # older than topic.md
    code, env = bcn(capsys, "transfer", str(tree / "KV7015/U01/T01"), "--export", "--handouts")
    assert code == 0, env["diagnostics"]
    names = _names(tree / env["zip"])
    assert "KV7015-U01-T01.outdated.handout.en.pdf" in names and "KV7015-U01-T01.handout.en.pdf" not in names
    assert [d["topic"] for d in env["diagnostics"] if d["code"] == "XL_HANDOUT_OUTDATED"] == ["KV7015-U01-T01"]


def test_import_ignores_a_handout(tree, tmp_path, capsys):
    back = tmp_path / "back"
    back.mkdir()
    (back / "KV7015-U01-T01.handout.en.pdf").write_bytes(b"%PDF-1.4 stand-in")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(back))
    assert "XFER_UNRECOGNIZED" not in {d["code"] for d in env["diagnostics"]}, env["diagnostics"]


# -- choosing what goes in the zip (bcn/handover.py) ----------------------------------------------

def _stocked(tree):
    """A topic with something for most parts: both scripts, both edit SRTs, an image and its
    Mandarin version, rendered slides and decks, and module documents in both languages."""
    t = tree / "KV7015/U01/T01"
    (t / "topic.zh.md").write_text("zh")
    (t / "edit").mkdir(exist_ok=True)
    if not (t / "edit/master.srt").exists():
        (t / "edit/master.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n")
    (t / "edit/master.zh.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n你好\n")
    (t / "assets/fig").mkdir(parents=True)
    (t / "assets/fig/a.png").write_bytes(b"png")
    (t / "assets/fig/a.zh.png").write_bytes(b"png-zh")
    for lang in ("en", "zh"):
        d = t / f"build/slides/{lang}"
        d.mkdir(parents=True)
        (d / ("KV7015-U01-T01-s01.png" if lang == "en" else "KV7015-U01-T01-zh-s01.png")).write_bytes(b"p")
        (t / f"build/deck.{lang}.pdf").write_bytes(b"%PDF")
    m = tree / "KV7015"
    (m / "assignment-1.md").write_text("# A\n")
    (m / "assignment-1.zh.md").write_text("# 甲\n")
    (m / "reading-list.md").write_text("# Reading\n")
    (m / "extra-notes.md").write_text("# Notes\n")
    (m / "build/qti").mkdir(parents=True)
    (m / "build/qti/KV7015-U01-quiz.zip").write_bytes(b"zip")
    (m / "build/assignment-1.pdf").write_bytes(b"%PDF")
    (m / "build/assignment-1-zh.pdf").write_bytes(b"%PDF")
    return t


def _export(capsys, path, *args):
    code, env = bcn(capsys, "transfer", str(path), "--export", *args)
    assert code == 0, env["diagnostics"]
    return env


@pytest.mark.parametrize("include,expected,absent", [
    ("script:en", {"KV7015-U01-T01.md"}, {"KV7015-U01-T01.zh.md"}),
    ("script:zh", {"KV7015-U01-T01.zh.md"}, {"KV7015-U01-T01.md"}),
    ("srt_edit", {"KV7015-U01-T01.srt", "KV7015-U01-T01.zh.srt"}, set()),
    ("assets", {"KV7015-U01-T01-assets/fig/a.png"}, {"KV7015-U01-T01-assets/fig/a.zh.png"}),
    ("assets_zh", {"KV7015-U01-T01-assets/fig/a.zh.png"}, {"KV7015-U01-T01-assets/fig/a.png"}),
    ("slide_png:en", {"KV7015-U01-T01-slides-en/KV7015-U01-T01-s01.png"}, {"KV7015-U01-T01-slides-zh/KV7015-U01-T01-zh-s01.png"}),
    ("deck_pdf", {"KV7015-U01-T01.deck.en.pdf", "KV7015-U01-T01.deck.zh.pdf"}, set()),
    ("assessments:zh", {"KV7015-assignment-1.zh.md"}, {"KV7015-assignment-1.md"}),
    ("readinglist", {"KV7015-reading-list.md"}, {"KV7015-course-map.md"}),
    ("extras:en", {"KV7015-extra-notes.md"}, set()),
    ("qti", {"KV7015-U01-quiz.zip"}, set()),
    ("doc_pdf:zh", {"KV7015-assignment-1-zh.pdf"}, {"KV7015-assignment-1.pdf"}),
])
def test_each_part_brings_its_own_files(tree, capsys, include, expected, absent):
    _stocked(tree)
    names = set(_names(tree / _export(capsys, tree / "KV7015", "--include", include)["zip"]))
    assert expected <= names and not (absent & names), names


def test_presets_and_what_the_translator_preset_records(tree, capsys):
    from .test_translation import _subtitled
    t = _subtitled(tree, capsys)
    _stocked(tree)
    env = _export(capsys, tree / "KV7015", "--preset", "translator")
    names = set(_names(tree / env["zip"]))
    assert {"KV7015-U01-T01.slides.md", "KV7015-U01-T01.en.srt", "KV7015-assignment-1.md", "KV7015-extra-notes.md"} <= names
    assert not {"KV7015-U01-T01.md", "KV7015-U01-T01.mp4", "KV7015-assignment-1.zh.md", "KV7015-reading-list.md"} & names
    rec = json.loads((t / "translation.json").read_text())
    assert {f["name"] for f in rec["exports"][-1]["files"]} >= {"KV7015-U01-T01.slides.md", "KV7015-U01-T01.en.srt"}

    code, env = bcn(capsys, "transfer", str(tree), "--export", "--preset", "backup")
    assert code == 0, env["diagnostics"]
    names = set(_names(tree / env["zip"]))
    assert {"KV7015-U01-T01.md", "KV7015-U01-T01.zh.md", "KV7015-assignment-1.zh.md", "programme.toml"} <= names
    assert not any(n.endswith((".slides.md", ".deck.en.pdf", "-quiz.zip")) for n in names)
    assert "full" in env["zip"]


def test_backup_state_is_left_out_below_the_root_and_refused_by_name(tree, capsys):
    env = _export(capsys, tree / "KV7015", "--preset", "backup")
    assert "programme.toml" not in _names(tree / env["zip"])
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--export", "--include", "state")
    assert code != 0 and env["diagnostics"][0]["code"] == "USAGE"


def test_a_topic_without_reviewed_subtitles_still_goes_and_is_not_recorded(tree, capsys):
    t = tree / "KV7015/U01/T01"
    env = _export(capsys, t, "--preset", "translator")
    names = set(_names(tree / env["zip"]))
    assert "KV7015-U01-T01.slides.md" in names and "KV7015-U01-T01.en.srt" not in names
    assert any(d["code"] == "XL_NOT_READY" and d["level"] == "warn" for d in env["diagnostics"])
    assert not (t / "translation.json").exists(), "nothing went for translation, so nothing is out"


def test_old_exports_are_pruned(tree, capsys):
    old = tree / "transfer/exports/20200101-000000-KV7015.zip"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"zip")
    age(old, 2 * 86400)
    _export(capsys, tree / "KV7015")
    assert not old.exists()


def test_an_import_takes_a_handover_and_a_translators_returns_together(tree, tmp_path, capsys):
    """One zip: a new topic (placed), a translator's .zh.md (through the translation checks),
    and our own context and built files (left alone)."""
    from .test_rules import zh_md
    from .test_translation import _subtitled
    _subtitled(tree, capsys)
    zpath = tmp_path / "mixed.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T02.md", topic_md("KV7015-U01-T02", title="Another"))
        z.writestr("KV7015-U01-T01.zh.md", zh_md())
        z.writestr("KV7015-U01-T01.en.srt", "1\n00:00:00,000 --> 00:00:01,000\nHi\n")
        z.writestr("KV7015-U01-T01.slides.md", "# x\n")
        z.writestr("KV7015-U01-T01.deck.en.pdf", "%PDF")
        z.writestr("KV7015-U01-T01-slides-en/KV7015-U01-T01-s01.png", "p")
        z.writestr("manifest.json", "{}")
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath))
    assert (tree / "KV7015/U01/T02/topic.md").is_file()
    assert (tree / "KV7015/U01/T01/topic.zh.md").read_text().startswith("---")
    kinds = {r["topic"]: r.get("kind") for r in env["results"]}
    assert kinds.get("KV7015-U01-T01") == "translation"
    assert set(env["ignored"]) == {"KV7015-U01-T01.en.srt", "KV7015-U01-T01.slides.md", "KV7015-U01-T01.deck.en.pdf",
                                   "KV7015-U01-T01-slides-en/KV7015-U01-T01-s01.png"}
    assert not any(d["code"] in ("XFER_UNRECOGNIZED", "XL_UNKNOWN_FILE") for d in env["diagnostics"])


def test_plan_holds_the_topic_a_translators_images_and_diagram_words_go_into(tree, tmp_path, capsys):
    zpath = tmp_path / "back.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T01.images/fig/a.png", "p")
        z.writestr("KV7015-U01-T02.diagrams.zh.md", "## x\n")
    code, env = bcn(capsys, "transfer", str(tree), "--import", str(zpath), "--plan")
    assert env["locks"] == ["KV7015/U01/T01", "KV7015/U01/T02"] and env["full"] is False


def test_import_dry_run_checks_a_translators_returns(tree, tmp_path, capsys):
    """A translator's slides in a dry run are checked as a real import would check them (here:
    a slide short of the English), and nothing is placed."""
    from .test_rules import zh_md
    zpath = tmp_path / "batch.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("KV7015-U01-T01.zh.md", zh_md(slides=5))
    code, env = bcn(capsys, "transfer", str(tree / "KV7015"), "--import", str(zpath), "--dry-run")
    result = next(r for r in env["results"] if r.get("kind") == "translation")
    assert result["action"] == "would_translate_with_problems"
    assert "MD_PARITY_COUNT" in {d["code"] for d in env["diagnostics"]}
    assert not (tree / "KV7015/U01/T01/topic.zh.md").exists()
