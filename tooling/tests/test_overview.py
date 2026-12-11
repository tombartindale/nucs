"""bcn overview: a student-facing module overview drafted from course-map.md."""

from __future__ import annotations

import json
from pathlib import Path

from bcn.cli import main
from bcn.commands.overview import student_interactive
from bcn.coursemap import load_course_map

MAP = """# KV7016 — Course map

Ten units. Between 60 and 84 minutes of video per unit.

## Unit 1 — How AI depends on data

**Overview.** How a model learns from data.

**Reading.** Sambasivan et al. (2021), Data Cascades in High-Stakes AI. An accessible introduction is still to be identified.

**Recording.** 24 minutes across 2 topics.

**Interactive element.** Quiz, targeting the belief that data can be sorted out later.

| Topic | Title | Minutes | Outcomes |
| --- | --- | --- | --- |
| U01-T01 | What an AI model does | 12 | LO2 |
| U01-T02 | How a model is trained | 12 | LO1 |

- **U01-T01** explains patterns. *[Interview: "explain that from scratch".]*

## Unit 2 — The data lifecycle

**Interactive element.** Activity: map the lifecycle for one organisation.

| Topic | Title | Minutes | Outcomes |
| --- | --- | --- | --- |
| U02-T01 | The data lifecycle | 10 | LO1 |

## Outcome coverage

| Outcome | Covered by |
| --- | --- |
| LO1 Role of data | U01-T02, U02-T01 |
| LO2 Data quality | U01-T01 |

## Flagged for the programme team

1. **Module code.** Something the team must resolve.
"""


def bcn(capsys, *args):
    code = main([*args, "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def _module(tmp_path: Path, text: str) -> Path:
    root = tmp_path / "prog"
    d = root / "KV7016"
    d.mkdir(parents=True)
    (root / "programme.toml").write_text('[programme]\nname = "test"\n')
    (d / "course-map.md").write_text(text)
    return root


def test_course_map_keeps_overview_and_interactive_per_unit(tmp_path):
    d = tmp_path / "KV7016"
    d.mkdir()
    (d / "course-map.md").write_text(MAP)
    cm = load_course_map(d)
    assert cm.overviews == {"U01": "How a model learns from data."}
    assert cm.interactives == {"U01": "Quiz, targeting the belief that data can be sorted out later.",
                               "U02": "Activity: map the lifecycle for one organisation."}


def test_student_wording():
    assert student_interactive("Quiz, targeting the belief that data can be sorted out later.") == "Quiz."
    assert student_interactive("Scenario quiz, where each wrong option is a shortcut.") == "Scenario quiz."
    assert student_interactive("Activity: map the lifecycle, as a rehearsal for Component 1.") == \
        "Map the lifecycle, as a rehearsal for Component 1."


def test_overview_command_writes_student_facing_markdown(tmp_path, capsys):
    root = _module(tmp_path, MAP)
    code, env = bcn(capsys, "overview", str(root / "KV7016"))
    assert code == 0, env["diagnostics"]
    assert env["results"][0]["units"] == 2
    assert env["results"][0]["path"] == "KV7016/extra-module-overview.md"
    out = (root / "KV7016" / "extra-module-overview.md").read_text()
    assert out == (
        "# KV7016 — Module overview\n\n"
        "This module has 2 units.\n\n"
        "## Learning outcomes\n\n"
        "- **LO1** Role of data\n"
        "- **LO2** Data quality\n\n"
        "## Unit 1 — How AI depends on data\n\n"
        "How a model learns from data.\n\n"
        "**Topics.**\n\n"
        "1. What an AI model does\n"
        "2. How a model is trained\n\n"
        "**Activity.** Quiz.\n\n"
        "## Unit 2 — The data lifecycle\n\n"
        "**Topics.**\n\n"
        "1. The data lifecycle\n\n"
        "**Activity.** Map the lifecycle for one organisation.\n"
    )
    for production in ("Interview", "Flagged", "Covered by", "Recording", "min", "Reading", "Sambasivan", "targeting", "still to be identified"):
        assert production not in out


def test_overview_never_replaces_an_edited_copy_unless_forced(tmp_path, capsys):
    root = _module(tmp_path, MAP)
    out = root / "KV7016" / "extra-module-overview.md"
    code, env = bcn(capsys, "overview", str(root / "KV7016"))
    assert code == 0 and not env["results"][0]["skipped"]
    out.write_text("# Edited by hand\n")

    code, env = bcn(capsys, "overview", str(root / "KV7016"))
    assert code == 0 and env["results"][0]["skipped"]
    assert any(d["code"] == "OVERVIEW_EXISTS" for d in env["diagnostics"])
    assert out.read_text() == "# Edited by hand\n"

    code, env = bcn(capsys, "overview", str(root / "KV7016"), "--force")
    assert code == 0 and not env["results"][0]["skipped"]
    assert out.read_text().startswith("# KV7016 — Module overview")
    kept = list((root / "KV7016" / ".history").glob("extra-module-overview.*.md"))
    assert [k.read_text() for k in kept] == ["# Edited by hand\n"]

    code, env = bcn(capsys, "overview", str(root / "KV7016"), "--force")  # nothing changed: no new version kept
    assert env["results"][0]["skipped"]
    assert len(list((root / "KV7016" / ".history").glob("extra-module-overview.*.md"))) == 1


def test_overview_is_an_additional_document(tmp_path, capsys):
    from bcn.tree import EXTRA_DOC_RE
    from bcn.doctranslation import TRANSLATED_DOC_RE
    from bcn.commands.overview import OUT_NAME
    assert EXTRA_DOC_RE.match(OUT_NAME) and TRANSLATED_DOC_RE.match(OUT_NAME)


def test_overview_missing_course_map(tmp_path, capsys):
    root = tmp_path / "prog"
    (root / "KV7016").mkdir(parents=True)
    (root / "programme.toml").write_text('[programme]\nname = "test"\n')
    code, env = bcn(capsys, "overview", str(root / "KV7016"))
    assert code == 1
    assert any(d["code"] == "DOC_MISSING" for d in env["diagnostics"])
