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
          --dry-run runs every one of those checks on the returned files as they are and
          writes nothing: what would be placed, and what would go back to the translator.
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

from .. import diagram, doctranslation, fsutil, handover, srt
from ..coursemap import load_course_map, validate_activity, validate_doc
from ..config import load
from ..envelope import Diagnostic, Envelope, Fail, TopicResult, sha256_file, utcnow
from ..markdown import parse
from ..rules import validate_topic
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


def text_diagrams(t: Topic) -> list[tuple[str, list[diagram.Phrase]]]:
    """(path under assets/, the phrases a translator gets) for each slide image that is an SVG
    with live text. A diagram whose text is all figures has no phrases, and still is not sent
    as an image: there is nothing in it to translate."""
    out = []
    for rel in t.slide_images():
        if rel.lower().endswith(".svg"):
            data = (t.dir / rel).read_bytes()
            if diagram.has_text(data):
                out.append((rel.removeprefix("assets/"), diagram.to_translate(data)))
    return out


DIAGRAMS_FORMAT = 2  # one numbered line per <text>, numbered by its place in the SVG (diagram.py)
DIAGRAMS_INTRO = ("Translate the words after each number. Keep every ## heading and every number exactly as they are. "
                  f"A | marks a line break. You may move it, add one or remove it. Some numbers are skipped: those "
                  "labels are figures and stay as they are.")


def diagrams_file(t: Topic, diagrams: list[tuple[str, list[diagram.Phrase]]]) -> str:
    """<topic_id>.diagrams.md: one section per diagram, one numbered line per <text> to translate."""
    lines = [f"# {t.id} — diagram text", "", DIAGRAMS_INTRO, ""]
    for rel, phrases in diagrams:
        if phrases:
            lines += [f"## {rel}", ""] + [f"{p.number}. {p.text}" for p in phrases] + [""]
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
    p.add_argument("--dry-run", action="store_true", help="with --import: check the returned files, write nothing")


RETURN_INSTRUCTIONS = (
    "For each topic, translate <topic_id>.slides.md and return it as <topic_id>.zh.md (same slides, same breaks, "
    "lang: zh, with the title: line and every slide heading translated), and translate <topic_id>.en.srt and "
    "return it as <topic_id>.zh.srt (same cue count, identical timings, translated text). "
    "For each assignment or activity document, return its name with .zh added before .md "
    "(KV7016-assignment-1.md -> KV7016-assignment-1.zh.md): the same structure, translated; "
    "a quiz keeps the same questions, in the same order, with the same correct answer(s). "
    "The same goes for each additional document (KV7016-extra-case-study.md, "
    "KV7016-U01-extra-notes.md): return it with .zh added before .md, every heading kept at the same level. "
    "<topic_id>.handout.en.pdf is context only (each slide with what is said over it): "
    "it is not translated or returned. A <topic_id>.outdated.handout.en.pdf was made before the "
    "script last changed: where it differs from <topic_id>.slides.md and the SRT, those are right. "
    "<topic_id>.images/ holds the images the slides show, named as topic.md refers to them "
    "(assets/diagram.png is <topic_id>.images/diagram.png). Translate or remake each one that "
    "has words in it, at the same size, and return it in <topic_id>.images/ under the same name. "
    "Return every image, including one with no words in it, unchanged: the Mandarin slides are not "
    "finished until each image has come back. "
    "The exception is a diagram listed in <topic_id>.diagrams.md: its words are there, numbered, and "
    "the diagram is built from them, so do not edit that image. Return <topic_id>.diagrams.zh.md with "
    "every ## heading and number unchanged and the words after each number translated; a | marks a "
    "line break, which may be moved, added or removed."
)


def _export(env: Envelope, target: Target) -> None:
    """bcn translation --export: the Transfer export's translator preset (bcn/handover.py)."""
    want = handover.parse_include(None, "translator", target.level == "root")
    transfer_cmd._export(env, target, want, nested=False, label="translator")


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


def _place_images(t: Topic, r: TopicResult, returned: list[tuple[str, Path]], dry_run: bool = False) -> dict[str, str]:
    """Each returned image beside its English one as assets/<name>.zh.<ext> (Topic.asset), by
    the name it was sent under. One identical to the English is the translator saying it needs
    no translating: it is placed all the same, since every image needs its Mandarin version
    before the Mandarin slides are finished (Topic.images_missing)."""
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
        actions[rel] = _place_zh(t, r, rel, f.read_bytes(), dry_run)
    return actions


def _place_zh(t: Topic, r: TopicResult, rel: str, data: bytes, dry_run: bool = False) -> str:
    """Write data as the Mandarin version of assets/<rel>, unless it is already there. One
    identical to the English is placed too (an image with no words, returned unchanged), and
    says so: "same as English". A dry run only says what it would do."""
    en = t.dir / "assets" / rel
    dest = t.dir / Topic.lang_variant(f"assets/{rel}", "zh")
    if dest.is_file() and dest.read_bytes() == data:
        return "unchanged"
    if data == en.read_bytes():
        if dry_run:
            return _would(r, t, dest, "replaced" if dest.exists() else "placed", " It is the same as the English.")
        fsutil.write_bytes(dest, data)
        r.diagnostics.append(Diagnostic("XL_IMPORTED", f"Placed {dest.relative_to(t.root)}, the same as the English.", topic=t.id,
                                        lang="zh", file=str(dest.relative_to(t.dir))))
        return "same as English"
    action = "replaced" if dest.exists() else "placed"
    if dry_run:
        return _would(r, t, dest, action)
    fsutil.write_bytes(dest, data)
    r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{action.capitalize()} {dest.relative_to(t.root)}.", topic=t.id, lang="zh",
                                    file=str(dest.relative_to(t.dir))))
    return action


def _would(r: TopicResult, t: Topic, dest: Path, action: str, note: str = "") -> str:
    """A dry run's note of what it would have written: "would_place" or "would_replace"."""
    r.diagnostics.append(Diagnostic("XL_WOULD_IMPORT", f"Would {action[:-1]} {dest.relative_to(t.root)}; nothing was written.{note}",
                                    topic=t.id, lang="zh", file=str(dest.relative_to(t.dir))))
    return f"would_{action[:-1]}"


def _sent_sha(t: Topic, rel: str) -> str | None:
    """The English diagram's sha256 as of the latest export that sent it (translation.json)."""
    rec = fsutil.read_json(t.translation_file) or {}
    for export in reversed(rec.get("exports", [])):
        for f in export.get("files", []):
            if f.get("name") == f"{t.id}{IMAGES_SUFFIX}/{rel}":
                return f.get("sha256")
    return None


def _sent_format(t: Topic) -> int:
    """The format of the latest <topic_id>.diagrams.md sent (translation.json). One sent before
    the format was recorded numbered every run of text in order (diagram.strings)."""
    rec = fsutil.read_json(t.translation_file) or {}
    for export in reversed(rec.get("exports", [])):
        for f in export.get("files", []):
            if f.get("name") == f"{t.id}{DIAGRAMS_SUFFIX}":
                return int(f.get("format") or 1)
    return DIAGRAMS_FORMAT


def _place_diagrams(t: Topic, r: TopicResult, returned: Path, dry_run: bool = False) -> dict[str, str]:
    """Each diagram in a returned <topic_id>.diagrams.zh.md, built from its English SVG with the
    translated words swapped in, as assets/<name>.zh.svg. A diagram whose numbered lines don't
    match the English, or whose English changed after it was sent, is not built: it goes back."""
    actions: dict[str, str] = {}
    name = returned.name
    sections = parse_diagrams_file(returned.read_text(encoding="utf-8", errors="replace"))
    current = dict(text_diagrams(t))
    fmt = _sent_format(t)  # translations map back by each <text>'s number, or (format 1) by order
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
        legacy = fmt < DIAGRAMS_FORMAT
        expected = list(range(1, len(diagram.strings(en)) + 1)) if legacy else [p.number for p in current[rel]]
        numbers = [n for n, _ in lines]
        if (numbers if legacy else sorted(numbers)) != expected:
            refuse("XL_DIAGRAM_PARITY", f"the English has {len(expected)} numbered lines ({_numbers(expected)}); the translation "
                   f"has {len(lines)} ({_numbers(numbers)}).",
                   "Every numbered line must come back, with its number unchanged." if not legacy else
                   "Every numbered line must come back, in order, with its number unchanged.")
            continue
        blank = [n for n, w in lines if not w.replace("|", "").strip()]
        if blank:
            refuse("XL_DIAGRAM_PARITY", f"line{'s' if len(blank) > 1 else ''} {', '.join(map(str, blank))} "
                   f"{'are' if len(blank) > 1 else 'is'} empty.", "Translate every numbered line.")
            continue
        built = diagram.apply_strings(en, [w for _, w in lines]) if legacy else diagram.apply_phrases(en, dict(lines))
        actions[rel] = _place_zh(t, r, rel, built, dry_run)
    return actions


def _numbers(ns: list[int]) -> str:
    return f"{', '.join(map(str, ns[:8]))}{'…' if len(ns) > 8 else ''}" if ns else "none"


def _import(env: Envelope, target: Target, source: str, args: argparse.Namespace | None, dry_run: bool = False) -> None:
    """Place the returned files and check them, or with dry_run check them as returned and
    write nothing: the same checks, run on the returned text instead of the placed file."""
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
        pending_md: dict[str, str] = {}  # dry run: topic id -> the slides as they would be placed
        pending_srt: dict[str, list] = {}  # dry run: topic id -> the returned subtitles, parsed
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
                note = " Its front matter said another language; lang was set to zh." if lang_fixed else ""
                if dry_run:
                    if kind == "md":
                        pending_md[tid] = data.decode("utf-8-sig", errors="replace")
                    else:
                        try:
                            pending_srt[tid] = srt.parse_file(f, "edit/master.zh.srt")
                        except Fail as e:
                            r.diagnostics.append(e.diagnostic)
                    note = note.replace("was set", "would be set")
                if dest.is_file() and dest.read_bytes() == data:
                    actions[kind] = "unchanged"
                    continue
                actions[kind] = "replaced" if dest.exists() else "placed"
                if dry_run:
                    actions[kind] = _would(r, t, dest, actions[kind], note)
                    continue
                fsutil.write_bytes(dest, data)
                r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{actions[kind].capitalize()} {dest.relative_to(t.root)}.{note}", topic=tid, lang="zh",
                                                file=str(dest.relative_to(t.dir))))
            images = _place_images(t, r, images_found.get(tid, []), dry_run)
            if tid in diagrams_found:
                images.update(_place_diagrams(t, r, diagrams_found[tid], dry_run))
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
        placed_docs: list[tuple[str, str, Path]] = []  # (module, local_rel, returned file), e.g. ("KV7015", "assignment-1.zh.md", …)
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
            elif dry_run:
                r.extra["action"] = "would_replace" if dest.exists() else "would_place"
                r.diagnostics.append(Diagnostic("XL_WOULD_IMPORT", f"Would {r.extra['action'][6:]} {rel}; nothing was written.",
                                                file=rel, lang="zh"))
            else:
                r.extra["action"] = "replaced" if dest.exists() else "placed"
                fsutil.write_bytes(dest, data)
                r.diagnostics.append(Diagnostic("XL_IMPORTED", f"{r.extra['action'].capitalize()} {rel}.", file=rel, lang="zh"))
            # What English it was made from, so status can tell when that changes (doctranslation).
            # Re-sending the same file still counts: it says this Mandarin is current.
            if not dry_run:
                doctranslation.record_translated(target.root / module, local_rel[:-len(".zh.md")] + ".md", utcnow())
            placed_docs.append((module, local_rel, f))
        if dry_run:
            # Checked here, while the returned files still exist (tmp goes below).
            _check_unplaced(target, placed, results, pending_md, pending_srt)
            _check_docs(target, placed_docs, doc_results, returned=True)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    if not results and not doc_results:
        return
    if dry_run:
        _return_to_translator(env, results, doc_results)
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

    _check_docs(target, placed_docs, doc_results, returned=False)
    _return_to_translator(env, results, doc_results)


def _check_unplaced(target: Target, topics: list[Topic], results: dict[str, TopicResult],
                    md: dict[str, str], srts: dict[str, list]) -> None:
    """A dry run's topic checks: validate --lang zh and the Mandarin subtitle check, as the
    import runs them after placing, but on the returned slides and subtitles (or what is
    already there, for the one of them not returned)."""
    for t in topics:
        r = results[t.id]
        _, diags = validate_topic(load(target.root, t.module_dir), t, "zh", text=md.get(t.id))
        r.extra["validate_ok"] = not any(d.level == "error" for d in diags)
        r.diagnostics.extend(d for d in diags if d.level != "info")
        cues = srts.get(t.id)
        if cues is None and t.srt("zh").is_file():
            try:
                cues = srt.parse_file(t.srt("zh"), "edit/master.zh.srt")
            except Fail as e:
                r.diagnostics.append(e.diagnostic)
        if cues is not None and t.srt("en").is_file():
            sub = subtitles_cmd.zh_untranslated(t, cues, "edit/master.zh.srt")
            r.extra["subtitles_ok"] = not sub
            r.diagnostics.extend(sub)
    for r in results.values():
        r.ok = r.ok and not any(d.level == "error" for d in r.diagnostics)


def _check_docs(target: Target, docs: list[tuple[str, str, Path]], doc_results: dict[str, TopicResult], returned: bool) -> None:
    """Each returned assignment/activity document, checked against the zh headings config and
    (for a quiz) against its English sibling's structure — scoped to just this one document,
    so (unlike check_topic's whole-topic validate) every error it finds is relevant to report.
    returned: check the returned file itself (a dry run), not the one placed."""
    for module, local_rel, f in docs:
        rel = f"{module}/{local_rel}"
        r = doc_results[rel]
        mdir = target.root / module
        docs_cfg = load(target.root, mdir)["documents"]
        cm = load_course_map(mdir, docs_cfg["course_map_headings"])
        path = f if returned else mdir / local_rel
        if PurePosixPath(local_rel).name.startswith("extra-"):
            diags = check_extra(path, mdir / local_rel.replace(".zh.md", ".md"), rel)
        elif local_rel.endswith("activity.zh.md"):
            u = local_rel.split("/")[0]
            diags = validate_activity(path, rel, docs_cfg["activity_headings"], cm.outcomes, module, u,
                                      docs_cfg["activity_types"], lang="zh", required_zh=docs_cfg["activity_headings_zh"],
                                      en_path=mdir / local_rel.replace(".zh.md", ".md"))
        else:
            diags = validate_doc(path, rel, docs_cfg["assignment_headings"], cm.outcomes, lang="zh",
                                 required_zh=docs_cfg["assignment_headings_zh"])
        r.diagnostics.extend(diags)
        r.ok = not any(d.level == "error" for d in r.diagnostics)


def _return_to_translator(env: Envelope, results: dict[str, TopicResult], doc_results: dict[str, TopicResult]) -> None:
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
        _import(env, target, args.source, args, dry_run=args.dry_run)
