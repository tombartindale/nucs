"""bcn subalign: correct a video editor's rough SRT against the topic's script, as a draft.

The editor (Premiere) produces subtitles timed to the edit but transcribed by speech
recognition. This replaces each cue's text with the script's own wording, keeping every cue
number and timestamp, using the same aligner as the srt-script-align Claude skill
(bcn/srtalign.py is a copy of the skill's scripts/align_srt.py, kept identical by a test).

Nothing is installed as the recorded SRT. The result is a draft in <topic>/build/align/:

    edit.srt      the SRT as given
    aligned.srt   the corrected SRT
    report.json   what changed, script text never spoken (a retake or cut needed), cues
                  with no script match (removed), and short cues beside long gaps (likely
                  retakes), plus the script's sha256 so a draft made against an older script
                  can be refused

The draft is accepted, after the person has gone through the report, by installing
aligned.srt as edit/master.srt in the usual way (the UI's accept route does that through
bcn transfer --import, with its refusal to overwrite a different SRT).

    bcn subalign <topic> --srt PATH
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .. import fsutil, srt, srtalign
from ..envelope import Envelope, Fail, TopicResult
from ..tree import Target

HELP = "align an editor's rough SRT to the topic's script, as a draft to accept"

ALIGN_DIR = "build/align"


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--srt", required=True, help="the editor's SRT (e.g. Premiere's export)")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    if target.level != "topic" or len(target.topics) != 1:
        raise Fail("USAGE", "subalign works on one topic.")
    if args.lang != "en":
        raise Fail("USAGE", "subalign aligns English subtitles only: the aligner matches words separated by spaces.")
    t = target.topics[0]
    src = Path(args.srt).expanduser()
    if not src.is_file():
        raise Fail("FS_MISSING", f"{args.srt} does not exist.")
    script = t.src("en")
    if not script.is_file():
        raise Fail("FS_MISSING", f"{t.rel}/topic.md does not exist.", topic=t.id, file=f"{t.rel}/topic.md")

    # The aligner assumes a well-formed SRT; check it first so a wrong file is refused plainly.
    try:
        cues = srt.parse_file(src, src.name)
    except Fail as f:
        raise Fail("SUBALIGN_SRT_INVALID", f"{src.name} is not a readable SRT: {f.diagnostic.message}", topic=t.id) from None
    if not cues:
        raise Fail("SUBALIGN_SRT_INVALID", f"{src.name} has no subtitle cues.", topic=t.id)

    r = TopicResult(t.id, t.rel)
    out = t.dir / ALIGN_DIR
    out.mkdir(parents=True, exist_ok=True)
    edit = out / "edit.srt"
    if src.resolve() != edit.resolve():
        shutil.copyfile(src, edit)
    aligned = out / "aligned.srt"
    try:
        with fsutil.atomic_path(aligned) as tmp:
            report = srtalign.align_files(str(script), str(edit), str(tmp))
    except SystemExit as e:  # the aligner exits when the script has no Say: narration
        raise Fail("SUBALIGN_NO_SCRIPT", f"{t.rel}/topic.md has no narration to align to ({e}).", topic=t.id) from None
    except (IndexError, ValueError, UnicodeDecodeError) as e:
        raise Fail("SUBALIGN_SRT_INVALID", f"{src.name} is not a readable SRT ({type(e).__name__}).", topic=t.id) from None
    report.update({
        "script_sha256": sha256(script), "edit_sha256": sha256(edit), "source_name": src.name,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    fsutil.write_json(out / "report.json", report)
    r.extra.update(report)
    r.extra["aligned"] = f"{t.rel}/{ALIGN_DIR}/aligned.srt"
    env.results.append(r)
