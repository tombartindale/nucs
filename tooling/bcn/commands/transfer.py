"""bcn transfer: a one-shot whole-tree handover, in or out, as a single zip.

--export  Zip every recognised content file in scope — course-map.md, assets.md,
          reading-list.md, assignment-N.md, activity.md (and either's .zh.md
          translation, once made), topic.md/topic.zh.md by default; add --media
          for topic assets/ and the edited video/subtitles
          too, and/or --slides for each topic's narration-stripped slide
          markdown (generated fresh from topic.md, the same text package would
          deliver, whether or not the topic has actually been packaged yet), and/or
          --handouts for each topic's slides-and-narration PDF (bcn render's
          handout, for a reader's context; import ignores it if it comes back) —
          under transfer/exports/, using the names bcn sync already knows (flat
          "KV7016-U01-T01.md" by default, or --nested for the pipeline's own
          layout).
--import  Take a zip or folder of files named either way, place each one at the
          path bcn sync's naming rules say it belongs at, and validate every
          topic touched. A file whose name matches no known pattern is reported,
          not guessed at. By default a file that already exists with different
          content is never overwritten: the diff comes back instead. --replace
          overwrites it anyway, for re-importing corrected content.
--full    Root-scope only. Everything --media already covers, plus programme.toml
          and themes/custom/ (if present) at the zip's top level, so the result is
          enough to rebuild the whole programme on a fresh server: a disaster-
          recovery backup, not just a content handover.

This exists for the same handover bcn sync used to do against a live OneDrive
folder, but as a one-time transfer with no persistent synced state: a content
creator or partner gets or sends one zip, not a live two-way folder.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import filecmp
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .. import doctranslation, fsutil, handover, storage
from ..envelope import Cancelled, Diagnostic, Envelope, Fail, TopicResult, sha256_file, utcnow
from ..markdown import parse
from ..progress import CANCEL, Progress
from ..runner import run_topics
from ..sync import local_to_remote, remote_to_local
from ..tree import EXTRA_DOC_RE, MODULE_RE, TOPIC_RE, UNIT_RE, Target, is_noise
from ..tree import resolve as resolve_target
from . import validate as validate_cmd

HELP = "export or import a whole module/unit as a single zip, no live shared folder needed"

# --full's two extras, read/written at the zip's top level rather than under a module —
# never collide with local_to_remote()'s module-prefixed flat names (those are always
# "XX0000-..."), or with a real nested module subfolder (always exactly 6 characters).
FULL_PROGRAMME_TOML = "programme.toml"
FULL_THEME_PREFIX = "themes/custom/"
# The assignment briefs' standard policy text (bcn docpdf), kept at the programme root.
FULL_ROOT_DOCS = ("assignment-policy.md", "assignment-policy.zh.md")
# --full's pipeline state: human decisions (review, translation), sync's baseline, and the
# step results / manifests that say what has already been built. Stored under state/ so the
# zip path is always "state/<module>/..." and import can accept exactly these paths, nothing else.
FULL_STATE_PREFIX = "state/"
FULL_STATE_ROOT = "sync-state.json"
STATE_PATH_RE = re.compile(r"[A-Z]{2}\d{4}/(?:translation\.json|U\d{2}/T\d{2}/(?:review\.json|translation\.json|(?:build|out)/[^/]+\.(?:json|csv)))")


def add_args(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--export", action="store_true", help="export the files beneath the path")
    g.add_argument("--import", dest="source", metavar="DIR_OR_ZIP_OR_MEDIA", help="import files from a folder, a .zip, or a single .mp4/.srt")
    p.add_argument("--media", action="store_true", help="export: also include assets/ and the edited video/subtitles")
    p.add_argument("--slides", action="store_true",
                   help="export: also include each topic's narration-stripped slide markdown (generated from topic.md)")
    p.add_argument("--handouts", action="store_true",
                   help="export: also include each topic's slides-and-narration handout PDF (from bcn render)")
    p.add_argument("--nested", action="store_true", help="export: use the pipeline's own U01/T01/topic.md layout, not the flat OneDrive names")
    p.add_argument("--include", default=None,
                   help="export: what goes in the zip, a comma list of parts (bcn/handover.py), each optionally :en or :zh, "
                        "e.g. slides,srt_reviewed,script:zh. Replaces --media/--slides/--handouts.")
    p.add_argument("--preset", choices=sorted(handover.PRESETS), default=None,
                   help="export: a set of parts, 'translator' or 'backup' (backup's pipeline state only at the programme root); "
                        "--include adds to it")
    p.add_argument("--full", action="store_true",
                   help="root scope only: a disaster-recovery backup, not just content -- implies --media, and also "
                        "carries programme.toml and themes/custom/")
    p.add_argument("--dry-run", action="store_true", help="import: report what would happen, write nothing")
    p.add_argument("--plan", action="store_true",
                   help="import: read only the file names and report, as 'scope', the narrowest existing "
                        "module/unit/topic every file would land under; place nothing")
    p.add_argument("--replace", action="store_true",
                   help="import: overwrite a file that already exists and differs, instead of refusing")
    p.add_argument("--init", action="store_true",
                   help="import --full: create the root (with a placeholder programme.toml) if it does not exist yet, "
                        "so a disaster-recovery restore has a root to resolve before --full's own programme.toml overwrites it")


# prepare() sets this on args when it actually bootstraps a placeholder root, so _import
# (same process, same args object) knows to let --full's own programme.toml overwrite that
# placeholder unconditionally rather than treating it as a real, protect-worthy conflict.
BOOTSTRAPPED_ATTR = "_transfer_bootstrapped"


def prepare(args: argparse.Namespace) -> None:
    """Runs before the path is resolved, so --init can create the root for a from-scratch
    --full restore — resolve()/find_root() need a programme.toml to find the root at all,
    the same bootstrap problem bcn sync --init solves for its own first-time case."""
    setattr(args, BOOTSTRAPPED_ATTR, False)
    if not args.init:
        return
    if not args.full or args.export:
        raise Fail("USAGE", "--init only makes sense with --import --full.")
    root = Path(args.path).expanduser()
    if (root / "programme.toml").is_file():
        return
    if root.exists() and any(root.iterdir()):
        raise Fail("USAGE", f"{root} exists and is not empty; --init only creates a new, empty programme root.")
    root.mkdir(parents=True, exist_ok=True)
    # Placeholder only: --full's own programme.toml in the zip overwrites this immediately
    # (it is read before any file is compared, so nothing else looks at it in between).
    (root / "programme.toml").write_text("[programme]\nname = \"\"\n", encoding="utf-8")
    setattr(args, BOOTSTRAPPED_ATTR, True)


def _state_entries(target: Target) -> list:
    """The backup's pipeline state: programme.toml, the assignment policy text, sync state, each topic's step results and
    review/translation records, and the custom theme, under state/ (FULL_STATE_PREFIX)."""
    E = handover.Entry
    out = []
    toml = target.root / FULL_PROGRAMME_TOML
    if toml.is_file():
        out.append(E(toml, None, FULL_PROGRAMME_TOML, None))
    for name in FULL_ROOT_DOCS:
        if (target.root / name).is_file():
            out.append(E(target.root / name, None, name, None))
    sync_state = target.root / FULL_STATE_ROOT
    if sync_state.is_file():
        out.append(E(sync_state, None, FULL_STATE_PREFIX + FULL_STATE_ROOT, None))
    for m in target.modules:  # each module's record of what its documents' translations were made from
        rec = doctranslation.record_path(target.root / m)
        if rec.is_file():
            out.append(E(rec, None, FULL_STATE_PREFIX + rec.relative_to(target.root).as_posix(), m))
    for t in target.topics:
        for f in [t.review_file, t.translation_file, *sorted(t.build.glob("*.json")), *sorted(t.build.glob("*.csv")), *sorted(t.out.glob("*.json"))]:
            if f.is_file():
                out.append(E(f, None, FULL_STATE_PREFIX + f.relative_to(target.root).as_posix(), t.module))
    theme_dir = target.root / "themes" / "custom"
    if theme_dir.is_dir():
        for f in sorted(theme_dir.rglob("*")):
            if f.is_file() and not is_noise(f.name):
                out.append(E(f, None, f"{FULL_THEME_PREFIX}{f.relative_to(theme_dir)}", None))
    return out


def _export(env: Envelope, target: Target, want: "handover.Want", nested: bool, label: str | None = None) -> None:
    """A zip of everything `want` asks for in the target's scope (bcn/handover.py), under
    transfer/exports/. A topic missing something only goes without it (the export says
    what); a topic whose reviewed English subtitles go is recorded as sent for translation."""
    from . import translation as xl
    full = ("state", None) in want
    if full and target.level != "root":
        raise Fail("USAGE", "Pipeline state (a full backup) only makes sense for the whole programme.",
                   hint="Run it against the programme root, not a module/unit/topic path.")
    handover.prune_exports(target.root)
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    scope = "programme-full" if full else (target.rel.replace("/", "-") if target.rel != "." else "programme")
    batch = f"{stamp}-{scope}" + (f"-{label}" if label and not full else "")
    exports = target.root / "transfer" / "exports"
    n = 2
    base = batch
    while (exports / f"{batch}.zip").exists():
        batch = f"{base}-{n}"
        n += 1

    plan = handover.build(target, want, nested, env, lambda: _state_entries(target))
    entries = plan.entries
    if not entries:
        env.diagnostics.append(Diagnostic("XFER_NOTHING_TO_EXPORT", "Nothing in scope matched what this export asks for.",
                                          hint="Check the path, and what is ticked: a topic needs a topic.md, a module needs a course-map.md, etc."))
        return

    exports.mkdir(parents=True, exist_ok=True)
    zpath = exports / f"{batch}.zip"
    manifest_files: list[dict] = []
    created = utcnow()
    sent: dict[str, list[dict]] = {}
    try:
        with fsutil.atomic_path(zpath) as tmp:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z, Progress("transfer", len(entries)) as prog:
                for e in entries:
                    if CANCEL.is_set():
                        prog.done(cancelled=True)
                        raise Cancelled()
                    with prog.topic(e.name) as tp:
                        tp.update(0, f"zipping {e.name}")
                        if e.src is not None and not e.src.is_file() and storage.is_remote(e.src):
                            # Video in the bucket: fetch it for this one entry only, so peak
                            # extra disk is a single video, not the whole export.
                            with storage.workspace(target.root, [e.src], exports) as local:
                                z.write(local[e.src], e.name)
                                digest, size = sha256_file(local[e.src]), local[e.src].stat().st_size
                        elif e.src is not None:
                            z.write(e.src, e.name)
                            digest, size = sha256_file(e.src), e.src.stat().st_size
                        else:
                            z.writestr(e.name, e.data or b"")
                            digest, size = hashlib.sha256(e.data or b"").hexdigest(), len(e.data or b"")
                        manifest_files.append({"module": e.module, "name": e.name, "sha256": digest})
                        if e.topic and e.record:
                            sent.setdefault(e.topic, []).append({"topic": e.topic, "name": e.record, "bytes": size, "sha256": digest, **(e.meta or {})})
                        tp.update(100, "zipped")
                prog.done()
                manifest = {"batch": batch, "created": created, "scope": target.rel, "nested": nested, "full": full,
                            "include": sorted(f"{p}:{lang}" if lang else p for p, lang in want), "files": manifest_files}
                if any(p in handover.TRANSLATOR_PARTS for p, _ in want):
                    manifest["return"] = xl.RETURN_INSTRUCTIONS
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    except Cancelled:
        env.cancelled = True
        return

    # Each topic whose reviewed English subtitles went is now out for translation (status), and
    # what went is what a returned diagram is checked against (translation._sent_sha).
    for t in target.topics:
        if t.id in plan.sent_for_translation:
            rec = fsutil.read_json(t.translation_file) or {}
            rec.setdefault("exports", []).append({"batch": batch, "at": created, "files": sent.get(t.id, [])})
            fsutil.write_json(t.translation_file, rec)
            env.diagnostics.append(Diagnostic("XL_EXPORTED", f"{t.id} sent for translation in {batch}.", topic=t.id, lang="zh"))

    # English documents going to a translator: what a returned translation of each was made from.
    if "return" in manifest:
        docs: dict[str, list[str]] = {}
        for e in entries:
            if e.src is not None and e.module and not e.topic:
                try:
                    rel = e.src.relative_to(target.root / e.module).as_posix()
                except ValueError:
                    continue
                if doctranslation.is_translated_doc(rel):
                    docs.setdefault(e.module, []).append(rel)
        for module, rels in docs.items():
            doctranslation.record_sent(target.root / module, rels, batch, created)

    env.artifacts.append(env.artifact(zpath, "transfer-export"))
    env.extra["batch"] = batch
    env.extra["zip"] = env.rel(zpath)
    env.extra["file_count"] = len(entries)
    env.extra["include"] = manifest["include"]
    r = TopicResult(target.rel, target.rel)
    r.ok = True
    r.extra["exported"] = len(entries)
    env.results.append(r)


def _module_of(rel: str) -> tuple[str | None, str]:
    """Splits a zip entry into (module, path relative to the module), trying a real
    module subfolder first (nested exports), then a flat name's own KV7016- prefix.
    The first branch checks the folder name is actually a module code (KV7015, not just
    any 6-character name — a plain top-level "assets" folder is also 6 characters and
    would otherwise be misread as one)."""
    parts = rel.split("/", 1)
    if len(parts) == 2 and MODULE_RE.fullmatch(parts[0]):
        return parts[0], parts[1]
    stem = Path(rel).name
    if len(stem) > 7 and stem[6] == "-" and MODULE_RE.fullmatch(stem[:6]):
        return stem[:6], rel
    return None, rel


def _in_scope(target: Target, module: str, local_rel: str) -> bool:
    """Whether a destination path falls under the target's scope — not just its module,
    since a unit- or topic-scoped import must not reach outside that unit/topic either."""
    if target.level == "root":
        return True
    if module not in target.modules:
        return False
    if target.level == "module":
        return True
    # unit/topic: target.rel is "MODULE/UNIT" or "MODULE/UNIT/TOPIC"; local_rel is
    # relative to the module, so it must start with the unit (and topic, if given).
    scope_within_module = "/".join(target.rel.split("/")[1:])
    return local_rel == scope_within_module or local_rel.startswith(scope_within_module + "/")


# A diff is only worth reading both files fully for, and only means anything for text:
# above this a conflict is just reported without one, matching how a binary (media) file
# already skipped the diff via UnicodeDecodeError.
DIFF_MAX_BYTES = 2 * 1024 * 1024


def _place(env: Envelope, rel: str, f: Path, dest: str, dry_run: bool, overwrite: bool = False) -> tuple[str, bool]:
    """Compares f (a staged import file) against the real path dest, streaming rather
    than reading either fully into memory — the file may be a multi-GB video. Returns
    (action, touched) for the caller's TopicResult/diagnostic and touched-module bookkeeping.
    overwrite skips the diff-protection entirely: only for the placeholder programme.toml
    a --full --init bootstrap just wrote, which is not real content worth protecting."""
    dest_path = Path(dest)
    r = TopicResult(rel, rel)
    env.results.append(r)
    r.extra["path"] = dest
    store = storage.remote(Path(env.root)) if env.root and dest_path.suffix == ".mp4" else None
    if store is not None:
        return _place_remote(r, store, rel, f, dest_path, dry_run, overwrite)
    if dest_path.is_file() and not overwrite:
        if filecmp.cmp(f, dest_path, shallow=False):
            r.extra["action"] = "unchanged"
            r.diagnostics.append(Diagnostic("XFER_UNCHANGED", f"{dest} already holds this content.", file=rel))
            return "unchanged", True
        diff = ""
        if f.stat().st_size <= DIFF_MAX_BYTES and dest_path.stat().st_size <= DIFF_MAX_BYTES:
            try:
                diff = "".join(difflib.unified_diff(dest_path.read_text("utf-8").splitlines(True), f.read_text("utf-8").splitlines(True),
                                                    fromfile=f"{dest} (on disk)", tofile=rel))
            except UnicodeDecodeError:
                pass  # binary (media): report the conflict without a text diff
        r.ok = False
        r.extra["action"] = "exists_differs"
        r.extra["diff"] = diff
        r.diagnostics.append(Diagnostic("XFER_EXISTS_DIFFERS", f"{dest} exists and differs; nothing was written.",
                                        file=rel, data={"diff": diff} if diff else None,
                                        hint="Review the diff. If the import is right, edit or remove the file on disk yourself."))
        return "exists_differs", False
    if dry_run:
        r.extra["action"] = "would_write"
    else:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with fsutil.atomic_path(dest_path) as tmp, open(f, "rb") as src_f, open(tmp, "wb") as out_f:
            shutil.copyfileobj(src_f, out_f)
        r.extra["action"] = "written"
        r.diagnostics.append(Diagnostic("XFER_WRITTEN", f"Wrote {dest}.", file=rel))
    return r.extra["action"], True


def _place_remote(r: TopicResult, store: "storage.Store", rel: str, f: Path, dest_path: Path, dry_run: bool,
                  overwrite: bool) -> tuple[str, bool]:
    """_place for a video when object storage is on: the bytes go to the bucket and the tree
    keeps a pointer. Same-content and exists-differs rules as for a local file; sameness is
    judged by sha256 against the pointer (or the local file, if not yet migrated)."""
    digest = sha256_file(f)
    ptr = storage.read_pointer(dest_path)
    existing = (ptr.get("sha256") if ptr else None) or (sha256_file(dest_path) if dest_path.is_file() else None)
    if (ptr or dest_path.is_file()) and not overwrite:
        if existing == digest:
            r.extra["action"] = "unchanged"
            r.diagnostics.append(Diagnostic("XFER_UNCHANGED", f"{dest_path} already holds this content.", file=rel))
            return "unchanged", True
        r.ok = False
        r.extra["action"] = "exists_differs"
        r.extra["diff"] = ""
        r.diagnostics.append(Diagnostic("XFER_EXISTS_DIFFERS", f"{dest_path} exists and differs; nothing was written.", file=rel,
                                        hint="Review it. If the import is right, remove the existing video yourself or import with replace."))
        return "exists_differs", False
    if dry_run:
        r.extra["action"] = "would_write"
    else:
        store.put(f, dest_path, sha256=digest)
        r.extra["action"] = "written"
        r.diagnostics.append(Diagnostic("XFER_WRITTEN", f"Wrote {store.key(dest_path)}.", file=rel))
    return r.extra["action"], True


MEDIA_SUFFIXES = (".mp4", ".srt")


def _import(env: Envelope, target: Target, source: str, dry_run: bool, full: bool, bootstrapped: bool = False, replace: bool = False) -> None:
    src = Path(source).expanduser()
    if not src.exists():
        raise Fail("FS_MISSING", f"{source} does not exist.")
    tmp = None
    touched_modules: set[str] = set()
    touched_topics: set[str] = set()  # module/unit/topic of each file written into a topic
    single = src if src.is_file() and src.suffix.lower() in MEDIA_SUFFIXES else None
    try:
        if single is not None:
            base = src.parent
        elif src.is_file() and src.suffix.lower() == ".zip":
            tmp = Path(tempfile.mkdtemp(prefix=".transfer-import-", dir=target.root))
            with zipfile.ZipFile(src) as z:
                members = [m for m in z.namelist() if not m.endswith("/") and not is_noise(Path(m).name) and "__MACOSX" not in m]
                with Progress("transfer-extract", len(members)) as prog:
                    for member in members:
                        if CANCEL.is_set():
                            prog.done(cancelled=True)
                            env.cancelled = True
                            return
                        with prog.topic(member) as tp:
                            tp.update(0, f"extracting {member}")
                            dest = tmp / member
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with z.open(member) as zf, open(dest, "wb") as out:
                                shutil.copyfileobj(zf, out)
                            tp.update(100, "extracted")
                    prog.done()
            base = tmp
        elif src.is_dir():
            base = src
        else:
            raise Fail("USAGE", f"{source} must be a folder, a .zip, or a single .mp4/.srt file.")

        returns: list[Path] = []
        if single is not None:
            files = [single]
        else:
            files = [f for f in sorted(base.rglob("*")) if f.is_file() and not is_noise(f.name) and "__MACOSX" not in f.parts and f.name != "manifest.json"]
            # A translator's returns go through the translation import's checks (below); what an
            # export makes for people or sends for context (rendered slides, PDFs, finished
            # video, the reviewed SRT, slides-only markdown) is never placed back. A full backup
            # restores its Mandarin files as they are, under the same rules as the rest.
            keep: list[Path] = []
            ignored: list[str] = []
            for f in files:
                rel = f.relative_to(base).as_posix()
                if not full and _is_translator_return(rel):
                    returns.append(f)
                elif handover.is_derived(rel):
                    ignored.append(rel)
                else:
                    keep.append(f)
            files = keep
            if ignored:
                env.extra["ignored"] = ignored
        with Progress("transfer", len(files)) as prog:
            for f in files:
                if CANCEL.is_set():
                    prog.done(cancelled=True)
                    env.cancelled = True
                    return
                rel = str(f.relative_to(base))
                with prog.topic(rel) as tp:
                    tp.update(0, f"placing {rel}")
                    if rel.startswith(FULL_STATE_PREFIX):
                        inner = rel[len(FULL_STATE_PREFIX):]
                        r = TopicResult(rel, rel)
                        if not full:
                            r.ok = False
                            r.extra["action"] = "refused"
                            r.diagnostics.append(Diagnostic("XFER_OUT_OF_SCOPE", f"{rel} is --full pipeline state; pass --full to import it.", file=rel))
                            env.results.append(r)
                        elif inner == FULL_STATE_ROOT:
                            _place(env, rel, f, str(target.root / inner), dry_run)
                        elif STATE_PATH_RE.fullmatch(inner):
                            module, local = inner.split("/", 1)
                            if not _in_scope(target, module, local):
                                r.ok = False
                                r.extra["action"] = "refused"
                                r.diagnostics.append(Diagnostic("XFER_OUT_OF_SCOPE", f"{inner} is outside {target.rel}, where this import was aimed.", file=rel))
                                env.results.append(r)
                            else:
                                action, touched = _place(env, rel, f, str(target.root / inner), dry_run)
                                if touched:
                                    touched_modules.add(module)
                                    touched_topics.add(_lock_path(module, local))
                        else:
                            r.ok = False
                            r.extra["action"] = "unrecognized"
                            r.diagnostics.append(Diagnostic("XFER_UNRECOGNIZED", f"'{rel}' is not a known pipeline state file; it was not placed.", file=rel))
                            env.results.append(r)
                        tp.update(100, "placed")
                        continue
                    if rel == FULL_PROGRAMME_TOML or rel in FULL_ROOT_DOCS or rel.startswith(FULL_THEME_PREFIX):
                        if not full:
                            r = TopicResult(rel, rel)
                            r.ok = False
                            r.extra["action"] = "refused"
                            r.diagnostics.append(Diagnostic("XFER_OUT_OF_SCOPE", f"{rel} is a --full extra; pass --full to import it.", file=rel))
                            env.results.append(r)
                        else:
                            overwrite = bootstrapped and rel == FULL_PROGRAMME_TOML
                            _place(env, rel, f, str(target.root / rel), dry_run, overwrite=overwrite)
                        tp.update(100, "placed")
                        continue
                    module, inner = _module_of(rel)
                    local_rel = remote_to_local(module, inner) if module else None
                    if not module or not local_rel:
                        r = TopicResult(rel, rel)
                        r.ok = False
                        r.extra["action"] = "unrecognized"
                        r.diagnostics.append(Diagnostic("XFER_UNRECOGNIZED", f"'{rel}' does not match a known file name; it was not placed.",
                                                        file=rel, hint="Check the file name against bcn sync's naming (e.g. KV7016-U01-T01.md, KV7016-course-map.md)."))
                        env.results.append(r)
                        tp.update(100, "unrecognized")
                        continue
                    if not _in_scope(target, module, local_rel):
                        r = TopicResult(rel, rel)
                        r.ok = False
                        r.extra["action"] = "refused"
                        r.diagnostics.append(Diagnostic("XFER_OUT_OF_SCOPE", f"{module}/{local_rel} is outside {target.rel}, where this import was aimed.", file=rel))
                        env.results.append(r)
                        tp.update(100, "refused")
                        continue
                    action, touched = _place(env, rel, f, str(target.root / module / local_rel), dry_run, overwrite=replace)
                    if touched:
                        touched_modules.add(module)
                        touched_topics.add(_lock_path(module, local_rel))
                    tp.update(100, action)
            prog.done()
        if returns:
            _import_returns(env, target, base, returns, dry_run)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    if touched_modules and not dry_run:
        # Re-resolved (the import may have created topic folders), and only the topics this
        # import wrote: the job queue holds just those (plan_locks), so any other topic,
        # even one under the same target, may be mid-write by another job.
        try:
            in_scope = resolve_target(str(target.path)).topics
        except Fail:
            in_scope = []
        all_topics = [t for t in in_scope if t.rel in touched_topics]
        if all_topics:
            sub = Target(target.root, target.path, target.level, target.rel, sorted(touched_modules), all_topics, [])
            step_env = Envelope("validate", target.rel, target.root)
            run_topics(step_env, sub, "validate", "en", lambda t, r, tp, cfg: validate_cmd.check_topic(t, r, tp, cfg, "en"))
            env.extra["validated"] = [{"topic": sr.topic, "ok": sr.ok} for sr in step_env.results]


_TOPIC_ZH = re.compile(r"[A-Z]{2}\d{4}-U\d{2}-T\d{2}\.zh\.(md|srt)")


def _is_translator_return(rel: str) -> bool:
    """A file a translator sends back: a topic's .zh.md/.zh.srt or a document's .zh.md under its
    flat name, an image in <topic_id>.images/, or a topic's .diagrams.zh.md."""
    from . import translation as xl
    parts = PurePosixPath(rel).parts
    name = parts[-1]
    return bool(xl._returned_image(parts) or xl._DIAGRAMS_ZH_RE.match(name) or _TOPIC_ZH.fullmatch(name)
                or xl.DOC_ZH_RE.match(name))


def _import_returns(env: Envelope, target: Target, base: Path, files: list[Path], dry_run: bool) -> None:
    """A translator's returns, placed and checked by bcn translation's import (slide parity,
    subtitle timings, quiz parity, diagram words), its results added to this import's."""
    from . import translation as xl
    if dry_run:
        for f in files:
            rel = f.relative_to(base).as_posix()
            r = TopicResult(rel, rel)
            r.extra.update({"action": "would_write", "kind": "translation"})
            env.results.append(r)
        return
    stage = Path(tempfile.mkdtemp(prefix=".transfer-returns-", dir=target.root))
    try:
        for f in files:
            dest = stage / f.relative_to(base)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest)
        sub = Envelope("translation", target.rel, target.root)
        xl._import(sub, target, str(stage), None)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    for r in sub.results:
        r.extra["kind"] = "translation"
        r.extra.setdefault("action", "translated" if r.ok else "translated_with_problems")
    env.results.extend(sub.results)
    env.diagnostics.extend(sub.diagnostics)
    if sub.extra.get("return_to_translator"):
        env.extra["return_to_translator"] = sub.extra["return_to_translator"]


def is_full_backup(src: Path) -> bool:
    """A zip or folder made by a full backup: its manifest says so, or it carries state/."""
    try:
        if src.is_file() and src.suffix.lower() == ".zip":
            with zipfile.ZipFile(src) as z:
                names = z.namelist()
                if any(n.startswith(FULL_STATE_PREFIX) for n in names):
                    return True
                man = next((n for n in names if n.rsplit("/", 1)[-1] == "manifest.json"), None)
                return bool(man and json.loads(z.read(man)).get("full"))
        if src.is_dir():
            if (src / FULL_STATE_PREFIX.rstrip("/")).is_dir():
                return True
            man = src / "manifest.json"
            return man.is_file() and bool((fsutil.read_json(man) or {}).get("full"))
    except (OSError, zipfile.BadZipFile, ValueError):
        return False
    return False


def _source_names(src: Path) -> list[str]:
    """The entry names an import would consider, as _import walks them, without
    extracting anything: a zip's member list, a folder's files, or a single media file."""
    if src.is_file() and src.suffix.lower() in MEDIA_SUFFIXES:
        return [src.name]
    if src.is_file() and src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src) as z:
            return [m for m in z.namelist() if not m.endswith("/") and not is_noise(Path(m).name) and "__MACOSX" not in m]
    if src.is_dir():
        return [str(f.relative_to(src)) for f in sorted(src.rglob("*"))
                if f.is_file() and not is_noise(f.name) and "__MACOSX" not in f.relative_to(src).parts]
    raise Fail("USAGE", f"{src} must be a folder, a .zip, or a single .mp4/.srt file.")


def _lock_path(module: str, local_rel: str) -> str:
    """What an import writing local_rel (relative to module) holds in the job queue: the
    topic directory for a file inside a topic, else the file's own path (course-map.md,
    a unit's activity.md), which overlaps nothing but itself and what contains it."""
    parts = local_rel.split("/")
    if len(parts) >= 3 and UNIT_RE.fullmatch(parts[0]) and TOPIC_RE.fullmatch(parts[1]):
        return "/".join([module, *parts[:2]])
    return f"{module}/{local_rel}"


def _placeable(source: str) -> list[tuple[str, str]]:
    """(module, path relative to the module) for each file an import of `source` would place,
    from the file names alone. --full extras and unrecognised names are left out: they are
    never written by a non-full import."""
    src = Path(source).expanduser()
    if not src.exists():
        raise Fail("FS_MISSING", f"{source} does not exist.")
    out: list[tuple[str, str]] = []
    for rel in _source_names(src):
        if rel == "manifest.json" or rel.startswith(FULL_STATE_PREFIX) or rel == FULL_PROGRAMME_TOML or rel in FULL_ROOT_DOCS or rel.startswith(FULL_THEME_PREFIX):
            continue
        module, inner = _module_of(rel)
        local_rel = remote_to_local(module, inner) if module else None
        if module and local_rel:
            out.append((module, local_rel))
    return out


def plan_locks(source: str) -> list[str]:
    """Exactly what an import of `source` writes, for the job queue to hold instead of the
    whole target: each topic it writes into (even one it is about to create) and each module-
    or unit-level file. Another job only has to wait if it runs on one of these."""
    from . import translation as xl
    locks = {_lock_path(m, r) for m, r in _placeable(source)}
    # A translator's images and diagram words write into their topic (assets/*.zh.*), though
    # no naming rule places them: hold that topic too.
    for rel in _source_names(Path(source).expanduser()):
        parts = PurePosixPath(rel).parts
        image = xl._returned_image(parts)
        diagrams = xl._DIAGRAMS_ZH_RE.match(parts[-1])
        tid = image[0] if image else diagrams.group(1) if diagrams else None
        if tid:
            m, u, t = tid.split("-")
            locks.add(f"{m}/{u}/{t}")
    locks = sorted(locks)
    return [x for x in locks if not any(x.startswith(y + "/") for y in locks)]


def plan_scope(root: Path, source: str) -> str:
    """The narrowest existing module/unit/topic directory every placeable file in `source`
    lands under, relative to the root ("." if they span modules, or none would be placed).
    Files that would never be placed (unrecognised names, --full extras) do not count, so
    a stray README in the zip does not widen the scope to the whole programme."""
    common: list[str] | None = None
    for module, local_rel in _placeable(source):
        # The file's own directory, as far down as it is a real unit/topic level.
        dirs = [module]
        for part, level_re in zip(local_rel.split("/")[:-1], (UNIT_RE, TOPIC_RE)):
            if not level_re.fullmatch(part):
                break
            dirs.append(part)
        if common is None:
            common = dirs
        else:
            n = 0
            while n < min(len(common), len(dirs)) and common[n] == dirs[n]:
                n += 1
            common = common[:n]
        if not common:
            return "."
    parts = common or []
    # A target has to exist to be resolved, and an import may be creating a new topic or unit.
    while parts and not (root / Path(*parts)).is_dir():
        parts = parts[:-1]
    return "/".join(parts) or "."


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    if args.plan:
        if args.export or args.full:
            raise Fail("USAGE", "--plan only makes sense with --import (and not --full, which is always the whole programme).")
        env.extra["scope"] = plan_scope(target.root, args.source)
        env.extra["locks"] = plan_locks(args.source)
        env.extra["full"] = is_full_backup(Path(args.source).expanduser())
        return
    if args.export:
        if args.include or args.preset:
            want = handover.parse_include(args.include, args.preset, target.level == "root")
            label = args.preset or "custom"
        else:  # the older flags, which still make the same zip they always did
            if args.full and target.level != "root":
                raise Fail("USAGE", "--full only makes sense for the whole programme.", hint="Run it against the programme root, not a module/unit/topic path.")
            want = handover.parse_include(",".join(handover.from_flags(args.media, args.slides, args.handouts, args.full)), None,
                                          target.level == "root")
            label = None
        _export(env, target, want, args.nested, label)
    else:
        if args.full and target.level != "root":
            raise Fail("USAGE", "--full only makes sense for the whole programme.", hint="Run it against the programme root, not a module/unit/topic path.")
        # A full backup is recognised by its contents, so restoring one needs no --full.
        if not args.full and target.level == "root" and is_full_backup(Path(args.source).expanduser()):
            args.full = True
        # A root with no module folders has no real configuration to protect (it is the shipped
        # placeholder, or one --init just made), so a --full restore may replace its programme.toml.
        empty_root = args.full and not target.modules
        _import(env, target, args.source, args.dry_run, args.full,
                bootstrapped=empty_root or getattr(args, BOOTSTRAPPED_ATTR, False), replace=args.replace)
