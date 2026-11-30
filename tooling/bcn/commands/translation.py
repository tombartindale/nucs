"""bcn translation: the batch handover to translation and back.

--export  For every topic in scope (all or nothing), put the English SRT (reviewed corrections
          applied), the narration-stripped slide markdown and, for context, the handout
          (each rendered slide with its narration, from bcn render), and the images its
          slides show, to be translated or remade (from assets/, in a <topic_id>.images/
          folder; a diagram drawn as SVG with live text sends its words instead, numbered
          in <topic_id>.diagrams.md), in a batch folder
          and zip under translation/exports/, with a manifest, and record the
          export in each topic's translation.json. In-scope assignment-N.md and
          unit activity.md documents ride along in the same batch, raw text
          (no stripping) under the flat name bcn sync already knows for them
          (KV7016-assignment-1.md, KV7016-U01-activity.md) — ready the same
          way a module document is ready anywhere else: no error from bcn
          validate's module-document checks. Additional documents (extra-<name>.md, in
          a module or a unit) go too, always: they have no structure to check.
--import  Take returned <topic_id>.zh.md / .zh.srt, <module>-assignment-N.zh.md and
          <module>-<unit>-activity.zh.md files from a folder or zip, place them
          as topic.zh.md/edit/master.zh.srt, assignment-N.zh.md and
          activity.zh.md (and each translated image in <topic_id>.images/ beside its
          English one as assets/<name>.zh.<ext>, which render --lang zh draws instead, and
          each diagram rebuilt from <topic_id>.diagrams.zh.md as assets/<name>.zh.svg), then run validate --lang zh (and subtitles --lang zh
          for topics) across the batch and report every failure together, so
          they go back to the translator in one message. A translated quiz is
          checked for parity against the English too: same questions, same
          correct answer(s) — only the wording may differ.
"""

from __future__ import annotations

import argparse
import hashlib
import datetime as _dt
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .. import diagram, fsutil
from ..coursemap import load_course_map, validate_activity, validate_doc
from ..config import load
from ..envelope import Diagnostic, Envelope, Fail, TopicResult, sha256_file, utcnow
from ..markdown import parse
from ..runner import run_topics
from ..state import TopicState, module_context, translation_export_reasons
from ..sync import local_to_remote, remote_to_local
from ..tree import EXTRA_DOC_RE, TOPIC_ID_RE, Target, Topic, is_noise, topic_from_id
from . import subtitles as subtitles_cmd
from . import transfer as transfer_cmd
from . import validate as validate_cmd

IMAGES_SUFFIX = ".images"  # <topic_id>.images/: a topic's slide images, to translate or remake
DIAGRAMS_SUFFIX = ".diagrams.md"  # <topic_id>.diagrams.md: the words of its SVG diagrams, numbered
_DIAGRAMS_ZH_RE = re.compile(r"^([A-Z]{2}\d{4}-U\d{2}-T\d{2})\.diagrams\.zh\.md$")
_SECTION = re.compile(r"^##\s+(.+?)\s*$")
_NUMBERED = re.compile(r"^\s*(\d+)\.(?:\s+(.*?))?\s*$")


def text_diagrams(t: Topic) -> list[tuple[str, list[str]]]:
    """(path under assets/, its words) for each slide image that is an SVG with live text."""
    out = []
    for rel in t.slide_images():
        if rel.lower().endswith(".svg"):
            data = (t.dir / rel).read_bytes()
            if diagram.has_text(data):
                out.append((rel.removeprefix("assets/"), [" ".join(w.split()) for w in diagram.strings(data)]))
    return out


def diagrams_file(t: Topic, diagrams: list[tuple[str, list[str]]]) -> str:
    """<topic_id>.diagrams.md: one section per diagram, one numbered line per piece of text."""
    lines = [f"# {t.id} — diagram text", "",
             "Translate the words after each number. Keep every ## heading and every number exactly as they are.", ""]
    for rel, words in diagrams:
        lines += [f"## {rel}", ""] + [f"{i}. {w}" for i, w in enumerate(words, 1)] + [""]
    return "\n".join(lines)


def parse_diagrams_file(text: str) -> dict[str, list[tuple[int, str]]]:
    """{path under assets/: [(number, words), ...]} from a returned <topic_id>.diagrams.zh.md.
    Lines that are neither a ## heading nor numbered (the title, the instruction) are ignored."""
    out: dict[str, list[tuple[int, str]]] = {}
    current: list[tuple[int, str]] | None = None
    for line in text.lstrip("\ufeff").splitlines():
        if m := _SECTION.match(line):
            current = out.setdefault(m.group(1), [])
        elif current is not None and (m := _NUMBERED.match(line)):
            current.append((int(m.group(1)), m.group(2) or ""))
    return out


def _returned_image(parts: tuple[str, ...]) -> tuple[str, str] | None:
    """(topic id, path under the topic's assets/) for a file inside a <topic_id>.images/ folder."""
    for i, part in enumerate(parts[:-1]):
        tid = part[: -len(IMAGES_SUFFIX)]
        if part.endswith(IMAGES_SUFFIX) and TOPIC_ID_RE.fullmatch(tid):
            rest = parts[i + 1:]
            if all(x not in ("", ".", "..") for x in rest):
                return tid, "/".join(rest)
    return None


DOC_ZH_RE = re.compile(r"^([A-Z]{2}\d{4})-(?:assignment-\d+|U\d{2}-activity|(?:U\d{2}-)?extra-[A-Za-z0-9_-]+)\.zh\.md$")
_HEADING = re.compile(r"^(#{1,6})\s+\S")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _heading_levels(text: str) -> list[int]:
    """The level of each markdown heading, in order, outside fenced code."""
    out: list[int] = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and (h := _HEADING.match(line)):
            out.append(len(h.group(1)))
    return out


def check_extra(zh_path: Path, en_path: Path, rel: str) -> list[Diagnostic]:
    """An additional document has no required structure, so a translation is only held to
    the English's own: the same headings, at the same levels, in the same order."""
    try:
        zh, en = _heading_levels(zh_path.read_text(encoding="utf-8")), _heading_levels(en_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        return [Diagnostic("XL_EXTRA_HEADINGS", f"{rel} could not be read as text: {e}.", file=rel, lang="zh", level="error")]
    if zh == en:
        return []
    n = next((i for i, (a, b) in enumerate(zip(zh, en)) if a != b), min(len(zh), len(en)))
    return [Diagnostic("XL_EXTRA_HEADINGS",
                       f"{rel} has {len(zh)} headings and the English has {len(en)}; they stop matching at heading {n + 1}.",
                       file=rel, lang="zh", level="error",
                       hint="Keep every heading of the English, at the same level and in the same order; translate only the words.")]

HELP = "export topics for translation, or import what comes back"


def add_args(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--export", action="store_true", help="export the topics beneath the path")
    g.add_argument("--import", dest="source", metavar="DIR_OR_ZIP", help="import returned files")


def _doc_scope(root: Path, module: str, unit: str | None) -> list[str]:
    """English assignment-N.md / unit activity.md names (relative to the module) in scope —
    the same unit-narrowing bcn transfer's _module_files() uses: assignment-N.md only at
    module/root scope, a unit's activity.md at any scope that reaches that unit."""
    mdir = root / module
    names: list[str] = []
    if unit is None:
        names.extend(sorted(p.name for p in mdir.glob("assignment-*.md") if not p.name.endswith(".zh.md")))
        names.extend(sorted(p.name for p in mdir.glob("extra-*.md") if EXTRA_DOC_RE.match(p.name)))
    unit_dirs = [mdir / unit] if unit else sorted(mdir.glob("U[0-9][0-9]"))
    for d in unit_dirs:
        if (d / "activity.md").is_file():
            names.append(f"{d.name}/activity.md")
        names.extend(f"{d.name}/{p.name}" for p in sorted(d.glob("extra-*.md")) if EXTRA_DOC_RE.match(p.name))
    return names


def _export(env: Envelope, target: Target) -> None:
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    scope = target.rel.replace("/", "-") if target.rel != "." else "programme"
    batch = f"{stamp}-{scope}"
    exports = target.root / "translation" / "exports"
    n = 2
    while (exports / batch).exists() or (exports / f"{batch}.zip").exists():
        batch = f"{stamp}-{scope}-{n}"
        n += 1
    out_dir = exports / batch
    ready: list[tuple[Topic, TopicResult]] = []
    for t in target.topics:
        r = TopicResult(t.id, t.rel)
        env.results.append(r)
        st = TopicState(t, module_context(t.root, t.module)).compute()
        en = st["en"]
        reasons = translation_export_reasons(en["steps"], t.subtitle_out("en", "srt").is_file(), st["unreviewed_mistranscriptions"])
        if reasons:
            r.ok = False
            r.diagnostics.append(Diagnostic("XL_NOT_READY", f"{t.id} is not ready to export: {'; '.join(reasons)}.", topic=t.id, lang="zh"))
            continue
        ready.append((t, r))

    unit = target.rel.split("/")[1] if target.level in ("unit", "topic") else None
    doc_ready: list[tuple[str, str, Path, TopicResult]] = []
    for m in target.modules:
        mdir = target.root / m
        diags = validate_cmd.module_documents(Target(target.root, mdir, "module", m, [m], [], []))
        for name in _doc_scope(target.root, m, unit):
            rel = f"{m}/{name}"
            r = TopicResult(rel, rel)
            env.results.append(r)
            if any(d.level == "error" for d in diags if d.file == rel):
                r.ok = False
                r.diagnostics.append(Diagnostic("XL_NOT_READY", f"{rel} is not ready to export: it has not passed validate.",
                                                file=rel, lang="zh"))
                continue
            doc_ready.append((m, name, mdir / name, r))

    if not (ready or doc_ready) or (len(ready) + len(doc_ready)) < len(env.results):
        # A batch is a handover: all of the scope goes, or none of it does.
        if ready or doc_ready:
            not_ready = len(env.results) - len(ready) - len(doc_ready)
            env.diagnostics.append(Diagnostic("XL_NOT_READY", f"Nothing was exported: {not_ready} of {len(env.results)} items are not ready.",
                                              hint="Fix them, or export a narrower scope."))
        return
    work = Path(tempfile.mkdtemp(prefix=".export-", dir=target.root))
    try:
        files = []
        for t, _r in ready:
            p = parse(t.src("en"), "topic.md", t.id)
            md = work / f"{t.id}.md"
            md.write_text(p.stripped_file(), encoding="utf-8")
            srt = work / f"{t.id}.en.srt"
            shutil.copyfile(t.subtitle_out("en", "srt"), srt)
            sent = [md, srt]
            # Context only, never returned: each slide as rendered, with what is said over it.
            # Not a condition of sending (the subtitles can go before the slides are rendered).
            # One older than the script still goes, named as outdated so the translator knows
            # the text may have moved on since; a topic with none at all goes without. Either
            # way the export says so.
            if t.handout_pdf().is_file() and fsutil.is_fresh([t.handout_pdf()], [t.src("en")]):
                handout = work / f"{t.id}.handout.en.pdf"
                shutil.copyfile(t.handout_pdf(), handout)
                sent.append(handout)
            elif t.handout_pdf().is_file():
                handout = work / f"{t.id}.outdated.handout.en.pdf"
                shutil.copyfile(t.handout_pdf(), handout)
                sent.append(handout)
                _r.diagnostics.append(Diagnostic("XL_HANDOUT_OUTDATED", "The batch has this topic's slides-and-narration handout, "
                                                 "but it is older than the script: it was rendered before the script last changed.",
                                                 topic=t.id, file=handout.name,
                                                 hint=f"Run bcn render {t.rel}, then export again to send a current one."))
            else:
                _r.diagnostics.append(Diagnostic("XL_NO_HANDOUT", "The batch has no slides-and-narration handout for this topic: "
                                                 "its slides have not been rendered since the script last changed.",
                                                 topic=t.id, hint=f"Run bcn render {t.rel}, then export again to include it."))
            # The words of each SVG diagram with live text, numbered, for the translator to
            # translate like the script: the Mandarin diagram is built from them on import.
            # A diagram whose words are outlines (no live text) goes as an image to edit, below.
            diagrams = text_diagrams(t)
            if diagrams:
                dfile = work / f"{t.id}{DIAGRAMS_SUFFIX}"
                dfile.write_text(diagrams_file(t, diagrams), encoding="utf-8")
                sent.append(dfile)
            for rel in t.slide_images():
                if rel.lower().endswith(".svg") and rel.removeprefix("assets/") not in {d for d, _ in diagrams}:
                    _r.diagnostics.append(Diagnostic("XL_DIAGRAM_NO_TEXT", f"{rel} has no live text, so it goes as an image for the "
                                                     "translator to edit.", topic=t.id, file=rel,
                                                     hint="Have Claude redraw it with every word as SVG <text> to send its words instead."))
            # The pictures on the slides, under the names topic.md gives them (assets/ dropped),
            # for the translator to translate or remake and send back under the same names.
            for rel in t.slide_images():
                dest = work / f"{t.id}{IMAGES_SUFFIX}" / rel.removeprefix("assets/")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(t.dir / rel, dest)
                sent.append(dest)
            for f in sent:
                files.append({"topic": t.id, "name": f.relative_to(work).as_posix(), "bytes": f.stat().st_size, "sha256": sha256_file(f)})
        for m, name, path, _r in doc_ready:
            remote_name = local_to_remote(m, name)
            dest = work / remote_name
            shutil.copyfile(path, dest)
            files.append({"topic": None, "document": f"{m}/{name}", "name": remote_name,
                          "bytes": dest.stat().st_size, "sha256": sha256_file(dest)})
        manifest = {
            "batch": batch, "created": utcnow(), "topics": [t.id for t, _ in ready],
            "documents": [f"{m}/{name}" for m, name, _, _ in doc_ready], "files": files,
            "return": "For each topic return <topic_id>.zh.md (same slides, same breaks, lang: zh, no Say blocks, "
                      "with the title: line and every slide heading translated) "
                      "and <topic_id>.zh.srt (same cue count, identical timings, translated text). "
                      "For each assignment or activity document, return its name with .zh added before .md "
                      "(KV7016-assignment-1.md -> KV7016-assignment-1.zh.md): the same structure, translated — "
                      "a quiz keeps the same questions, in the same order, with the same correct answer(s). "
                      "The same goes for each additional document (KV7016-extra-case-study.md, "
                      "KV7016-U01-extra-notes.md): return it with .zh added before .md, every heading kept at the same level. "
                      "<topic_id>.handout.en.pdf is context only (each slide with what is said over it): "
                      "it is not translated or returned. A <topic_id>.outdated.handout.en.pdf was made before the "
                      "script last changed: where it differs from <topic_id>.md and the SRT, those are right. "
                      "<topic_id>.images/ holds the images the slides show, named as topic.md refers to them "
                      "(assets/diagram.png is <topic_id>.images/diagram.png). Translate or remake each one that "
                      "has words in it, at the same size, and return it in <topic_id>.images/ under the same name; "
                      "an image returned unchanged, or not returned, keeps the English. "
                      "The exception is a diagram listed in <topic_id>.diagrams.md: its words are there, numbered, and "
                      "the diagram is built from them, so do not edit that image. Return <topic_id>.diagrams.zh.md with "
                      "every ## heading and number unchanged and the words after each number translated.",
        }
        fsutil.write_json(work / "manifest.json", manifest)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work), out_dir)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    zpath = out_dir.with_suffix(".zip")
    with fsutil.atomic_path(zpath) as tmp:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(out_dir.rglob("*")):
                if f.is_file():
                    z.write(f, f"{batch}/{f.relative_to(out_dir).as_posix()}")
    for t, r in ready:
        rec = fsutil.read_json(t.translation_file) or {}
        rec.setdefault("exports", []).append({
            "batch": batch, "at": manifest["created"],
            "files": [f for f in files if f["topic"] == t.id],
        })
        fsutil.write_json(t.translation_file, rec)
        r.extra["batch"] = batch
        r.diagnostics.append(Diagnostic("XL_EXPORTED", f"{t.id} exported in batch {batch}.", topic=t.id, lang="zh"))
    for m, name, _path, r in doc_ready:
        r.extra["batch"] = batch
        r.diagnostics.append(Diagnostic("XL_EXPORTED", f"{m}/{name} exported in batch {batch}.", file=f"{m}/{name}", lang="zh"))
    env.artifacts.append(env.artifact(zpath, "translation-export"))
    env.extra["batch"] = batch
    env.extra["folder"] = env.rel(out_dir)
    env.extra["zip"] = env.rel(zpath)


_FRONT = re.compile(r"\A(---[ \t]*\r?\n)(.*?)(\r?\n---[ \t]*(?:\r?\n|\Z))", re.S)
_LANG_LINE = re.compile(r"(?m)^lang[ \t]*:.*$")


def _set_lang_zh(data: bytes) -> tuple[bytes, bool]:
    """A translated topic.zh.md with its front matter's lang put right. Translators translate
    the content and leave `lang: en` as they found it, which only fails validation for a
    value nobody needs them to change. Returns the bytes unchanged when there is no
    front-matter block to correct (validate then reports that as it would anyway)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data, False
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    m = _FRONT.match(text[len(bom):])
    if not m:
        return data, False
    fm = m.group(2)
    new = _LANG_LINE.sub("lang: zh", fm) if _LANG_LINE.search(fm) else fm.rstrip("\r\n") + "\nlang: zh"
    if new == fm:
        return data, False
    body = text[len(bom):]
    return (bom + body[:m.start(2)] + new + body[m.end(2):]).encode("utf-8"), True


def _place_images(t: Topic, r: TopicResult, returned: list[tuple[str, Path]]) -> dict[str, str]:
    """Each returned image beside its English one as assets/<name>.zh.<ext> (Topic.asset), by
    the name it was sent under. One identical to the English is the translator leaving it as
    it was: nothing is written, and the slide keeps the English."""
    actions: dict[str, str] = {}
    by_name: dict[str, list[str]] = {}
    for a in t.slide_images():
        by_name.setdefault(PurePosixPath(a).name, []).append(a.removeprefix("assets/"))
    for rel, f in sorted(returned):
        # A lone file name (one image dropped on the Transfer page) finds its slide image by
        # name, wherever under assets/ it lives, as long as only one has that name.
        if "/" not in rel and not (t.dir / "assets" / rel).is_file() and len(by_name.get(rel, [])) == 1:
            rel = by_name[rel][0]
        en = t.dir / "assets" / rel
        if not en.is_file():
            r.diagnostics.append(Diagnostic("XL_UNKNOWN_FILE", f"{t.id}{IMAGES_SUFFIX}/{rel} is not an image this topic has; it was not placed.",
                                            topic=t.id, lang="zh", level="warn",
                                            hint="Return each image under the name it was sent with."))
            continue
        actions[rel] = _place_zh(t, r, rel, f.read_bytes())
    return actions


def _place_zh(t: Topic, r: TopicResult, rel: str, data: bytes) -> str:
    """Write data as the Mandarin version of assets/<rel>, unless it is the English or already there."""
    en = t.dir / "assets" / rel
    dest = t.dir / Topic.lang_variant(f"assets/{rel}", "zh")
    if data == en.read_bytes():
        return "same as English"
    if dest.is_file() and dest.read_bytes() == data:
        return "unchanged"
    action = "replaced" if dest.exists() else "placed"
    fsutil.write_bytes(dest, data)
    r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{action.capitalize()} {dest.relative_to(t.root)}.", topic=t.id, lang="zh",
                                    file=str(dest.relative_to(t.dir))))
    return action


def _sent_sha(t: Topic, rel: str) -> str | None:
    """The English diagram's sha256 as of the latest export that sent it (translation.json)."""
    rec = fsutil.read_json(t.translation_file) or {}
    for export in reversed(rec.get("exports", [])):
        for f in export.get("files", []):
            if f.get("name") == f"{t.id}{IMAGES_SUFFIX}/{rel}":
                return f.get("sha256")
    return None


def _place_diagrams(t: Topic, r: TopicResult, returned: Path) -> dict[str, str]:
    """Each diagram in a returned <topic_id>.diagrams.zh.md, built from its English SVG with the
    translated words swapped in, as assets/<name>.zh.svg. A diagram whose numbered lines don't
    match the English, or whose English changed after it was sent, is not built: it goes back."""
    actions: dict[str, str] = {}
    name = returned.name
    sections = parse_diagrams_file(returned.read_text(encoding="utf-8", errors="replace"))
    current = dict(text_diagrams(t))
    for rel, lines in sorted(sections.items()):
        def refuse(code: str, msg: str, hint: str) -> None:
            r.diagnostics.append(Diagnostic(code, f"{name}, {rel}: {msg}", topic=t.id, lang="zh", file=name, level="error", hint=hint))
            actions[rel] = "refused"
        if rel not in current:
            r.diagnostics.append(Diagnostic("XL_UNKNOWN_FILE", f"{name} has a section for {rel}, which is not a diagram this topic's "
                                            "slides show; it was ignored.", topic=t.id, lang="zh", file=name, level="warn"))
            continue
        en = (t.dir / "assets" / rel).read_bytes()
        sent = _sent_sha(t, rel)
        if sent and sent != hashlib.sha256(en).hexdigest():
            refuse("XL_DIAGRAM_CHANGED", "the English diagram has changed since it was sent, so its words may no longer line up.",
                   "Export the topic again and send the new diagram text.")
            continue
        want = len(current[rel])
        numbers = [n for n, _ in lines]
        if numbers != list(range(1, want + 1)):
            refuse("XL_DIAGRAM_PARITY", f"the English has {want} numbered lines (1 to {want}); the translation has "
                   f"{len(lines)} ({', '.join(map(str, numbers[:8]))}{'…' if len(numbers) > 8 else ''}).",
                   "Every numbered line must come back, in order, with its number unchanged.")
            continue
        blank = [n for n, w in lines if not w.strip()]
        if blank:
            refuse("XL_DIAGRAM_PARITY", f"line{'s' if len(blank) > 1 else ''} {', '.join(map(str, blank))} "
                   f"{'are' if len(blank) > 1 else 'is'} empty.", "Translate every numbered line.")
            continue
        actions[rel] = _place_zh(t, r, rel, diagram.apply_strings(en, [w for _, w in lines]))
    return actions


def _import(env: Envelope, target: Target, source: str, args: argparse.Namespace) -> None:
    src = Path(source).expanduser()
    if not src.exists():
        raise Fail("FS_MISSING", f"{source} does not exist.")
    tmp = None
    try:
        if src.is_file() and src.suffix.lower() == ".zip":
            tmp = Path(tempfile.mkdtemp(prefix=".import-", dir=target.root))
            with zipfile.ZipFile(src) as z:
                for member in z.namelist():
                    name = Path(member).name
                    image = _returned_image(Path(member).parts)
                    if image and not member.endswith("/") and not is_noise(name):
                        dest = tmp / f"{image[0]}{IMAGES_SUFFIX}" / image[1]  # kept in its folder, not flattened
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(z.read(member))
                        continue
                    if name and not member.endswith("/") and not is_noise(name) and "__MACOSX" not in member:
                        (tmp / name).write_bytes(z.read(member))
            base = tmp
        elif src.is_dir():
            base = src
        else:
            raise Fail("USAGE", f"{source} must be a folder or a .zip.")
        found: dict[str, dict[str, Path]] = {}
        doc_found: dict[str, Path] = {}  # "<module>/<local_rel>" -> the returned .zh.md file
        images_found: dict[str, list[tuple[str, Path]]] = {}  # topic id -> (path under assets/, file)
        diagrams_found: dict[str, Path] = {}  # topic id -> its returned <topic_id>.diagrams.zh.md
        for f in sorted(base.rglob("*")):
            if not f.is_file() or is_noise(f.name) or "__MACOSX" in f.parts:
                continue
            if image := _returned_image(f.relative_to(base).parts):
                images_found.setdefault(image[0], []).append((image[1], f))
                continue
            if dm := _DIAGRAMS_ZH_RE.match(f.name):
                diagrams_found[dm.group(1)] = f
                continue
            m = re.match(r"^([A-Z]{2}\d{4}-U\d{2}-T\d{2})\.zh\.(md|srt)$", f.name)
            if m:
                found.setdefault(m.group(1), {})[m.group(2)] = f
                continue
            dm = DOC_ZH_RE.match(f.name)
            local_rel = remote_to_local(dm.group(1), f.name) if dm else None
            if dm and local_rel:
                doc_found[f"{dm.group(1)}/{local_rel}"] = f
                continue
            # The manifest, the handout and the English diagram text are ours, sent for context:
            # a batch returned whole is fine.
            if f.name != "manifest.json" and not f.name.endswith((".handout.en.pdf", DIAGRAMS_SUFFIX)):
                env.diagnostics.append(Diagnostic("XL_UNKNOWN_FILE",
                                                  f"'{f.name}' is not a <topic_id>.zh.md/.zh.srt, <module>-assignment-N.zh.md, "
                                                  f"or <module>-<unit>-activity.zh.md file; ignored.", file=f.name))
        in_scope = {t.id for t in target.topics}
        placed: list[Topic] = []
        results: dict[str, TopicResult] = {}
        for tid in sorted(set(found) | set(images_found) | set(diagrams_found)):
            kinds = found.get(tid, {})
            t = topic_from_id(target.root, tid)
            r = TopicResult(tid, t.rel)
            results[tid] = r
            env.results.append(r)
            if not t.dir.is_dir() or (target.level != "root" and tid not in in_scope):
                r.ok = False
                r.diagnostics.append(Diagnostic("XL_UNKNOWN_FILE", f"{tid} is not a topic under {target.rel}; its files were not placed.", topic=tid, lang="zh"))
                continue
            actions = {}
            for kind, f in kinds.items():
                dest = t.src("zh") if kind == "md" else t.srt("zh")
                data = f.read_bytes()
                lang_fixed = False
                if kind == "md":
                    data, lang_fixed = _set_lang_zh(data)
                if dest.is_file() and dest.read_bytes() == data:
                    actions[kind] = "unchanged"
                    continue
                actions[kind] = "replaced" if dest.exists() else "placed"
                fsutil.write_bytes(dest, data)
                note = " Its front matter said another language; lang was set to zh." if lang_fixed else ""
                r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{actions[kind].capitalize()} {dest.relative_to(t.root)}.{note}", topic=tid, lang="zh",
                                                file=str(dest.relative_to(t.dir))))
            images = _place_images(t, r, images_found.get(tid, []))
            if tid in diagrams_found:
                images.update(_place_diagrams(t, r, diagrams_found[tid]))
            # A return of just one file (re-sent slides, a single upload) is fine when the
            # other is already in place; only report what the topic still has none of.
            # (Images or diagram text alone are not a return of the slides or subtitles at all.)
            missing = {k for k in {"md", "srt"} - set(kinds) if kinds and not (t.src("zh") if k == "md" else t.srt("zh")).is_file()}
            if missing:
                r.diagnostics.append(Diagnostic("FS_MISSING", f"The return for {tid} has no {' or '.join('.zh.' + k for k in sorted(missing))} file.",
                                                topic=tid, lang="zh"))
            r.extra["files"] = actions
            if images:
                r.extra["images"] = images
            if kinds:  # images alone change what render --lang zh draws, not what validate checks
                placed.append(t)
        placed_docs: list[tuple[str, str]] = []  # (module, local_rel), e.g. ("KV7015", "assignment-1.zh.md")
        doc_results: dict[str, TopicResult] = {}
        for key, f in sorted(doc_found.items()):
            module, local_rel = key.split("/", 1)
            rel = f"{module}/{local_rel}"
            r = TopicResult(rel, rel)
            doc_results[rel] = r
            env.results.append(r)
            if not transfer_cmd._in_scope(target, module, local_rel):
                r.ok = False
                r.diagnostics.append(Diagnostic("XL_UNKNOWN_FILE", f"{rel} is outside {target.rel}; it was not placed.", file=rel, lang="zh"))
                continue
            dest = target.root / module / local_rel
            data = f.read_bytes()
            if dest.is_file() and dest.read_bytes() == data:
                r.extra["action"] = "unchanged"
            else:
                r.extra["action"] = "replaced" if dest.exists() else "placed"
                fsutil.write_bytes(dest, data)
                r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{r.extra['action'].capitalize()} {rel}.", file=rel, lang="zh"))
            placed_docs.append((module, local_rel))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    if not results and not doc_results:
        return
    # Check the whole batch at once: slide parity, then the Mandarin subtitles.
    sub = Target(target.root, target.path, target.level, target.rel, target.modules, placed, [])
    for step, fn in () if not placed else (
        ("validate", lambda t, r, tp, cfg: validate_cmd.check_topic(t, r, tp, cfg, "zh")),
        ("subtitles", lambda t, r, tp, cfg: subtitles_cmd.subtitles_topic(t, r, tp, cfg, "zh", True, stable=False)),
    ):
        step_env = Envelope(step, target.rel, target.root)
        run_topics(step_env, sub, step, "zh", fn)
        for sr in step_env.results:
            r = results[sr.topic]
            r.extra[f"{step}_ok"] = sr.ok
            r.diagnostics.extend(d for d in sr.diagnostics if d.level != "info")
    for r in results.values():
        r.ok = not any(d.level == "error" for d in r.diagnostics)

    # Each returned assignment/activity document, checked against the zh headings config and
    # (for a quiz) against its English sibling's structure — scoped to just this one document,
    # so (unlike check_topic's whole-topic validate) every error it finds is relevant to report.
    for module, local_rel in placed_docs:
        rel = f"{module}/{local_rel}"
        r = doc_results[rel]
        mdir = target.root / module
        docs_cfg = load(target.root, mdir)["documents"]
        cm = load_course_map(mdir, docs_cfg["course_map_headings"])
        path = mdir / local_rel
        if PurePosixPath(local_rel).name.startswith("extra-"):
            diags = check_extra(path, mdir / local_rel.replace(".zh.md", ".md"), rel)
        elif local_rel.endswith("activity.zh.md"):
            u = local_rel.split("/")[0]
            diags = validate_activity(path, rel, docs_cfg["activity_headings"], cm.outcomes, module, u,
                                      docs_cfg["activity_types"], lang="zh", required_zh=docs_cfg["activity_headings_zh"])
        else:
            diags = validate_doc(path, rel, docs_cfg["assignment_headings"], cm.outcomes, lang="zh",
                                 required_zh=docs_cfg["assignment_headings_zh"])
        r.diagnostics.extend(diags)
        r.ok = not any(d.level == "error" for d in diags)

    env.extra["return_to_translator"] = [
        {"topic": d.topic, "code": d.code, "message": d.message}
        for r in results.values() for d in r.diagnostics
        if d.level == "error" and d.code in ("MD_PARITY_COUNT", "MD_PARITY_BREAK", "MD_SAY_IN_ZH", "MD_ZH_UNTRANSLATED",
                                             "XL_DIAGRAM_PARITY", "XL_DIAGRAM_CHANGED",
                                             "FS_MISSING")
    ] + [
        {"topic": r.topic, "code": d.code, "message": d.message}
        for r in doc_results.values() for d in r.diagnostics if d.level == "error"
    ]


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    if args.export:
        _export(env, target)
    else:
        _import(env, target, args.source, args)
