"""bcn docedit: replace a module document's text, safely, then validate the whole module.

  bcn docedit <module> --doc course-map.md --from FILE [--expect-sha SHA] [--dry-run]
  bcn docedit <module> --doc U01/activity.md --from FILE
  bcn docedit <module> --doc assignment-1.md --from FILE
  bcn docedit <module> --doc assignment-1.zh.md --from FILE
  bcn docedit <module> --doc assignment-3.md --delete [--dry-run]

--doc must be one of the module documents bcn already recognises: course-map.md,
assets.md, reading-list.md, assignment-N.md, a unit's activity.md, or either's
.zh.md translation (bcn translation places these; this is also how a hand
correction to a returned translation gets saved). Anything else is refused —
this is the one place that decides what counts as an editable module document,
so nothing else needs its own copy of that list.

Generalizes bcn edit's sha-conflict and .history/ versioning (edit.py works on
exactly one topic's topic.md/topic.zh.md; module documents have no topic, no
language split, and are validated by module_documents() instead of
validate_topic()). --dry-run runs the *whole* module's checks with the edited
text substituted in for this one file, so a cross-file effect (e.g. editing
course-map.md's outcomes) shows up before you save, the same reason
validate_topic() takes a text override for topic.md.

--delete removes an assignment brief that is no longer part of the module: the
English assignment-N.md and its assignment-N.zh.md translation, if any, go to
.history/ (the same place a replaced version goes, so nothing is lost), and their
PDFs in build/ are removed. Only assignment briefs can be deleted: a module
always has its course map, and a unit's activity belongs to the unit.
"""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

from .. import fsutil
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..tree import Target
from .docpdf import assignment_pdf_path
from .validate import module_documents

HELP = "save edited text for a module document, then validate the module"
KEEP_VERSIONS = 30
DELETABLE_RE = re.compile(r"^assignment-\d+\.md$")
DOC_NAME_RE = re.compile(r"^(?:course-map\.md|assets\.md|reading-list\.md|assignment-\d+(?:\.zh)?\.md|U\d{2}/activity(?:\.zh)?\.md)$")


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--doc", required=True, metavar="RELATIVE_PATH",
                   help="which module document, relative to the module (e.g. course-map.md, U01/activity.md)")
    p.add_argument("--from", dest="source", help="file holding the edited text")
    p.add_argument("--delete", action="store_true",
                   help="remove an assignment brief (and its translation) instead; both go to .history/")
    p.add_argument("--expect-sha", help="SHA-256 of the file as it was when editing began")
    p.add_argument("--dry-run", action="store_true", help="validate the text; write nothing")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    if target.level != "module":
        raise Fail("USAGE", "docedit works on one module directory.")
    if not DOC_NAME_RE.match(args.doc):
        raise Fail("USAGE", f"'{args.doc}' is not a module document bcn recognises.",
                   hint="Use course-map.md, assets.md, reading-list.md, assignment-N.md, U01/activity.md, or either's .zh.md.")
    m = target.modules[0]
    mdir = target.root / m
    doc_path = mdir / args.doc
    rel = f"{m}/{args.doc}"
    if args.delete:
        if args.source:
            raise Fail("USAGE", "--delete and --from cannot be used together.")
        _delete(args, env, target, m, doc_path, rel)
        return
    if not args.source:
        raise Fail("USAGE", "--from is required unless --delete is given.")
    source = Path(args.source)
    if not source.is_file():
        raise Fail("FS_MISSING", f"{args.source} does not exist.")
    text = source.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    new_bytes = text.encode("utf-8")
    old_bytes = doc_path.read_bytes() if doc_path.is_file() else None
    current_sha = _sha(old_bytes) if old_bytes is not None else None

    r = TopicResult(rel, rel)
    env.results.append(r)
    if args.expect_sha and current_sha and args.expect_sha != current_sha and not args.dry_run:
        r.ok = False
        r.extra["current_sha256"] = current_sha
        raise Fail("EDIT_CONFLICT", f"{args.doc} has changed on disk since you started editing; nothing was written.",
                   file=rel, hint="Reload to see the new version (your text is kept to copy from), or save again to overwrite it.")

    diags = module_documents(target, override_path=doc_path, override_text=text)
    r.diagnostics.extend(diags)

    if args.dry_run:
        r.extra.update({"written": False, "sha256": current_sha})
    elif old_bytes == new_bytes:
        r.extra.update({"written": False, "sha256": current_sha})
    else:
        if old_bytes is not None:
            fsutil.save_with_history(doc_path, old_bytes, keep=KEEP_VERSIONS)
        fsutil.write_bytes(doc_path, new_bytes)
        r.extra.update({"written": True, "sha256": _sha(new_bytes)})
        r.diagnostics.append(Diagnostic("EDIT_SAVED", f"Saved {args.doc}.", file=rel))
    # Saving succeeded even if the document still has problems: they are reported, not a
    # failure to save (matches bcn edit's own rule for topic.md).
    r.ok = True
    env.extra["validation_ok"] = not any(d.level == "error" for d in diags)
    env.extra["counts"] = {lvl: sum(1 for d in diags if d.level == lvl) for lvl in ("error", "warn", "info")}
    env.extra["diagnostics_are_validation"] = True


def _delete(args: argparse.Namespace, env: Envelope, target: Target, m: str, doc_path: Path, rel: str) -> None:
    if not DELETABLE_RE.match(args.doc):
        raise Fail("USAGE", f"'{args.doc}' cannot be deleted; only an assignment brief (assignment-N.md) can.",
                   hint="Deleting assignment-N.md also deletes its assignment-N.zh.md translation.")
    if not doc_path.is_file():
        raise Fail("FS_MISSING", f"{args.doc} does not exist.", file=rel)
    zh_path = doc_path.with_name(doc_path.name[: -len(".md")] + ".zh.md")
    sources = [p for p in (doc_path, zh_path) if p.is_file()]
    pdfs = [pdf for p in sources if (pdf := assignment_pdf_path(target.root, m, p.name)).is_file()]

    r = TopicResult(rel, rel)
    env.results.append(r)
    removed = [str(p.relative_to(target.root)) for p in sources + pdfs]
    if not args.dry_run:
        for p in sources:
            fsutil.save_with_history(p, p.read_bytes(), keep=KEEP_VERSIONS)
            p.unlink()
        for pdf in pdfs:
            pdf.unlink(missing_ok=True)
        r.diagnostics.append(Diagnostic("EDIT_DELETED", f"Deleted {', '.join(p.name for p in sources)}; "
                                        f"the text is kept in {m}/.history/.", file=rel))
    r.extra.update({"deleted": not args.dry_run, "removed": removed})
    # The rest of the module, as it stands without this brief (on a dry run, the brief is still
    # there and is checked as usual: the module's other documents never refer to an assignment).
    diags = module_documents(target)
    r.diagnostics.extend(diags)
    r.ok = True
    env.extra["validation_ok"] = not any(d.level == "error" for d in diags)
    env.extra["counts"] = {lvl: sum(1 for d in diags if d.level == lvl) for lvl in ("error", "warn", "info")}
    env.extra["diagnostics_are_validation"] = True
