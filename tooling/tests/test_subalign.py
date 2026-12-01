"""bcn subalign: an editor's rough SRT corrected against the topic's script, as a draft."""

from __future__ import annotations

import json
from pathlib import Path

from bcn.cli import main

from .conftest import topic_md

SKILL_SCRIPT = Path(__file__).resolve().parents[2] / "authoring" / "reference" / "skills" / "srt-script-align" / "scripts" / "align_srt.py"
BCN_COPY = Path(__file__).resolve().parents[1] / "bcn" / "srtalign.py"


def bcn(capsys, *args):
    code = main([*args, "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def srt(*texts: str) -> str:
    return "".join(f"{i}\n00:00:{2 * i:02d},000 --> 00:00:{2 * i + 1:02d},500\n{t}\n\n" for i, t in enumerate(texts, 1))


def test_bcn_uses_the_skills_aligner_unchanged():
    # One aligner: the Claude skill's script, copied into bcn. Update both together.
    assert BCN_COPY.read_bytes() == SKILL_SCRIPT.read_bytes()


def test_a_rough_srt_is_corrected_to_the_script_as_a_draft(tree, tmp_path, capsys):
    topic = tree / "KV7015" / "U01" / "T01"
    (topic / "topic.md").write_text(topic_md(slides=1))
    say = next(line for line in (topic / "topic.md").read_text().splitlines() if "**Say:**" in line)
    words = say.split("**Say:**", 1)[1].split()
    half = len(words) // 2
    rough = tmp_path / "KV7015-U01-T01_mp4.srt"
    rough.write_text(srt(" ".join(w.lower().strip(".,") for w in words[:half]), " ".join(w.lower().strip(".,") for w in words[half:])))

    code, env = bcn(capsys, "subalign", str(topic), "--srt", str(rough))
    assert code == 0, env["diagnostics"]
    r = env["results"][0]
    assert (r["cues_in"], r["cues_out"]) == (2, 2)
    assert r["aligned"] == "KV7015/U01/T01/build/align/aligned.srt"
    aligned = (topic / "build" / "align" / "aligned.srt").read_text(encoding="utf-8-sig")
    assert " ".join(aligned.split()).count(words[0]) >= 1 and words[-1] in aligned  # script's own capitalisation and punctuation
    report = json.loads((topic / "build" / "align" / "report.json").read_text())
    assert report["source_name"] == rough.name and len(report["script_sha256"]) == 64
    assert not (topic / "edit" / "master.srt").exists(), "a draft is never installed as the recorded SRT"


def test_a_file_that_is_not_an_srt_is_refused(tree, tmp_path, capsys):
    topic = tree / "KV7015" / "U01" / "T01"
    (topic / "topic.md").write_text(topic_md(slides=1))
    bad = tmp_path / "notes.srt"
    bad.write_text("just some notes\nwith no cues\n")
    code, env = bcn(capsys, "subalign", str(topic), "--srt", str(bad))
    assert code != 0 and [d["code"] for d in env["diagnostics"]] == ["SUBALIGN_SRT_INVALID"]


def test_needs_one_topic_with_a_script(tree, tmp_path, capsys):
    rough = tmp_path / "x.srt"
    rough.write_text(srt("hello"))
    code, env = bcn(capsys, "subalign", str(tree / "KV7015"), "--srt", str(rough))
    assert code != 0 and [d["code"] for d in env["diagnostics"]] == ["USAGE"]
    (tree / "KV7015" / "U01" / "T01" / "topic.md").unlink()
    code, env = bcn(capsys, "subalign", str(tree / "KV7015" / "U01" / "T01"), "--srt", str(rough))
    assert code != 0 and [d["code"] for d in env["diagnostics"]] == ["FS_MISSING"]
