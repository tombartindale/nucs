"""What can go in an exported zip (bcn transfer --export), and the files each choice brings.

One catalogue of parts, grouped as the Transfer page shows them, each optionally per
language (EN/ZH). A request names parts (`slides`, `script:zh`, `assessments`), or a preset
(`translator`, `backup`) that stands for a set of them. build() turns a request and a scope
into the zip's entries; transfer._export writes them.

Built outputs (rendered slides, deck PDFs, delivery subtitles, finished video, quiz
packages, document PDFs) are for handing to people: the pipeline rebuilds them, so the backup
preset leaves them out and an import ignores them if they come back (is_derived()).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import fsutil, storage
from .config import load
from .envelope import Diagnostic, Envelope, Fail
from .markdown import parse
from .sync import local_to_remote
from .tree import EXTRA_DOC_RE, Target, Topic, is_noise

LANGS = ("en", "zh")


@dataclass(frozen=True)
class Part:
    id: str
    group: str
    label: str
    help: str
    langs: tuple[str, ...] = ()   # () for a part with no language choice
    root_only: bool = False


PARTS: list[Part] = [
    Part("script", "Scripts", "Script", "topic.md, with the narration", LANGS),
    Part("slides", "Scripts", "Slides only", "the slide text without the narration, as <topic>.slides.md"),
    Part("slide_png", "Rendered slides", "Slide images", "each rendered slide as a PNG", LANGS),
    Part("deck_pdf", "Rendered slides", "Deck PDF", "the rendered slides as one PDF", LANGS),
    Part("handout", "Rendered slides", "Slides-and-narration PDF", "each slide with what is said over it (English)"),
    Part("srt_reviewed", "Subtitles", "Reviewed English subtitles",
         "the English SRT with the reviewed corrections, as <topic>.en.srt: what the translator works from"),
    Part("srt_edit", "Subtitles", "Edit subtitles", "edit/master.srt as it came from the editor (or translator)", LANGS),
    Part("srt_delivery", "Subtitles", "Delivery subtitles", "the SRT delivered with the finished video", LANGS),
    Part("assets", "Images", "Originals", "every file in each topic's assets/ folder"),
    Part("assets_zh", "Images", "Mandarin versions", "the translated images already in (assets/*.zh.*)"),
    Part("images", "Images", "To translate", "the images the slides show, in <topic>.images/, to translate or remake"),
    Part("diagrams", "Images", "Diagram words", "the words of each SVG diagram, one numbered line per label, in <topic>.diagrams.md"),
    Part("video_edit", "Video", "Edited video", "edit/master.mp4, the editor's cut"),
    Part("video_final", "Video", "Finished video", "the composed video, every layout", LANGS),
    Part("coursemap", "Module documents", "Course map", "course-map.md and the asset requests (assets.md)"),
    Part("readinglist", "Module documents", "Reading list", "the published reading-list.md"),
    Part("assessments", "Module documents", "Assessments", "assignment briefs and unit activities", LANGS),
    Part("extras", "Module documents", "Additional documents", "extra-<name>.md, module and unit", LANGS),
    Part("qti", "Module documents", "Quiz packages", "each unit quiz as a QTI package for the LMS"),
    Part("doc_pdf", "Module documents", "Document PDFs", "the printed assessments, module map and reading list", LANGS),
    Part("state", "Backup", "Pipeline state",
         "step results, review and translation records, programme.toml and the custom theme: whole programme only",
         root_only=True),
]
BY_ID = {p.id: p for p in PARTS}

PRESETS: dict[str, list[str]] = {
    "translator": ["slides", "handout", "srt_reviewed", "images", "diagrams", "assessments:en", "extras:en"],
    "backup": ["script", "srt_edit", "assets", "assets_zh", "video_edit", "coursemap", "readinglist",
               "assessments", "extras", "state"],
}
TRANSLATOR_PARTS = {"slides", "handout", "srt_reviewed", "images", "diagrams"}

Want = frozenset[tuple[str, str | None]]


def parse_include(spec: str | None, preset: str | None, root: bool) -> Want:
    """The (part, language-or-None) pairs a request asks for. `spec` is a comma list of part
    ids, each optionally :en or :zh (a part with languages and no suffix means both). A
    preset adds its parts; a root-only part is dropped from a preset below the root, and
    refused when asked for by name."""
    out: set[tuple[str, str | None]] = set()
    tokens: list[tuple[str, bool]] = []
    if preset:
        if preset not in PRESETS:
            raise Fail("USAGE", f"No preset '{preset}'. Choose from {', '.join(PRESETS)}.")
        tokens += [(t, True) for t in PRESETS[preset]]
    tokens += [(t.strip(), False) for t in (spec or "").split(",") if t.strip()]
    for token, from_preset in tokens:
        pid, _, lang = token.partition(":")
        part = BY_ID.get(pid)
        if part is None:
            raise Fail("USAGE", f"'{pid}' is not something an export can include.",
                       hint=f"Choose from {', '.join(p.id for p in PARTS)}.")
        if part.root_only and not root:
            if from_preset:
                continue
            raise Fail("USAGE", f"{part.label} only goes in an export of the whole programme.")
        if lang and lang not in part.langs:
            raise Fail("USAGE", f"'{token}': {part.label} has no {lang} version.")
        if part.langs:
            out.update((pid, x) for x in ([lang] if lang else part.langs))
        else:
            out.add((pid, None))
    return frozenset(out)


def from_flags(media: bool, slides: bool, handouts: bool, full: bool) -> list[str]:
    """The parts the old export flags stood for, so existing commands keep making the same zip."""
    if full:
        return list(PRESETS["backup"])
    parts = ["script", "coursemap", "readinglist", "assessments", "extras"]
    if media:
        parts += ["assets", "assets_zh", "video_edit", "srt_edit"]
    if slides:
        parts.append("slides")
    if handouts:
        parts.append("handout")
    return parts


@dataclass
class Entry:
    src: Path | None          # a file on disk (or a bucket pointer's media path)
    data: bytes | None        # or generated content
    name: str                 # its name inside the zip
    module: str | None
    topic: str | None = None  # for a translator part: the topic it belongs to
    record: str | None = None  # its name in the topic's translation.json export record
    meta: dict | None = None   # more for that record (a diagrams.md's format)


@dataclass
class Plan:
    entries: list[Entry] = field(default_factory=list)
    sent_for_translation: set[str] = field(default_factory=set)  # topic ids whose reviewed SRT went


def _has(want: Want, pid: str, lang: str | None = None) -> bool:
    return (pid, lang) in want


def _topic_name(t: Topic, nested: bool, flat: str, inner: str) -> str:
    """A per-topic generated or built file's name: flat '<tid><flat>', or nested '<module>/<unit>/<topic>/<inner>'."""
    return f"{t.module}/{t.unit}/{t.code}/{inner}" if nested else f"{t.id}{flat}"


def _content_name(module: str, local_rel: str, nested: bool) -> str:
    """A content file's name, as bcn sync names it (so import puts it back where it came from)."""
    if nested:
        return f"{module}/{local_rel}"
    return local_to_remote(module, local_rel) or f"{module}-{local_rel.replace('/', '-')}"


def _is_zh_variant(p: Path) -> bool:
    return p.stem.endswith(".zh")


def _topic_entries(t: Topic, want: Want, nested: bool, plan: Plan, env: Envelope) -> None:
    from .commands import translation as xl
    from .state import TopicState, module_context, translation_export_reasons
    m = t.module
    add = plan.entries.append

    def content(p: Path) -> None:
        if p.is_file() or storage.is_remote(p):
            add(Entry(p, None, _content_name(m, p.relative_to(t.root / m).as_posix(), nested), m))

    for lang in LANGS:
        if _has(want, "script", lang):
            content(t.src(lang))
        if _has(want, "srt_edit", lang):
            content(t.srt(lang))
    if _has(want, "video_edit"):
        content(t.video)

    if _has(want, "assets") or _has(want, "assets_zh"):
        for f in sorted(t.assets.rglob("*")) if t.assets.is_dir() else []:
            if not f.is_file() or is_noise(f.name) or any(x.startswith(".") for x in f.relative_to(t.assets).parts):
                continue
            if _has(want, "assets_zh" if _is_zh_variant(f) else "assets"):
                content(f)

    en = t.src("en")
    if _has(want, "slides") and en.is_file():
        add(Entry(None, parse(en, "topic.md", t.id).stripped_file().encode("utf-8"),
                  _topic_name(t, nested, ".slides.md", "slides.md"), m, t.id, f"{t.id}.slides.md"))

    for lang in LANGS:
        if _has(want, "slide_png", lang):
            for png in t.slide_pngs(lang):
                add(Entry(png, None, _topic_name(t, nested, f"-slides-{lang}/{png.name}", f"slides-{lang}/{png.name}"), m))
        if _has(want, "deck_pdf", lang) and t.deck_pdf(lang).is_file():
            add(Entry(t.deck_pdf(lang), None, _topic_name(t, nested, f".deck.{lang}.pdf", f"deck.{lang}.pdf"), m))
        if _has(want, "srt_delivery", lang) and t.composed_srt(lang).is_file():
            add(Entry(t.composed_srt(lang), None,
                      _topic_name(t, nested, f".{lang}.delivery.srt", f"delivery.{lang}.srt"), m))
        if _has(want, "video_final", lang):
            layouts = load(t.root, t.module_dir)["compose"]["layouts"]
            for layout in layouts:
                v = t.composed(lang, layout)
                if v.is_file() or storage.is_remote(v):
                    add(Entry(v, None, _topic_name(t, nested, f".{v.name}", v.name), m))

    if _has(want, "handout") and en.is_file():
        h = t.handout_pdf()
        if h.is_file() and fsutil.is_fresh([h], [en]):
            add(Entry(h, None, _topic_name(t, nested, ".handout.en.pdf", "handout.en.pdf"), m, t.id, f"{t.id}.handout.en.pdf"))
        elif h.is_file():
            add(Entry(h, None, _topic_name(t, nested, ".outdated.handout.en.pdf", "outdated.handout.en.pdf"), m, t.id,
                      f"{t.id}.outdated.handout.en.pdf"))
            env.diagnostics.append(Diagnostic("XL_HANDOUT_OUTDATED", f"{t.id}'s slides-and-narration PDF is older than its "
                                              "script; it goes as <topic>.outdated.handout.en.pdf.", topic=t.id,
                                              hint=f"Run bcn render {t.rel}, then export again to send a current one."))
        else:
            env.diagnostics.append(Diagnostic("XL_NO_HANDOUT", f"{t.id} has no slides-and-narration PDF, so none goes.",
                                              topic=t.id, hint=f"Run bcn render {t.rel}, then export again."))

    if _has(want, "srt_reviewed"):
        srt = t.subtitle_out("en", "srt")
        st = TopicState(t, module_context(t.root, t.module)).compute()
        reasons = translation_export_reasons(st["en"]["steps"], srt.is_file(), st["unreviewed_mistranscriptions"])
        if srt.is_file():
            add(Entry(srt, None, _topic_name(t, nested, ".en.srt", "reviewed.en.srt"), m, t.id, f"{t.id}.en.srt"))
            plan.sent_for_translation.add(t.id)
        if reasons:
            env.diagnostics.append(Diagnostic(
                "XL_NOT_READY",
                f"{t.id}: {'; '.join(reasons)}. {'Its subtitles go as they are.' if srt.is_file() else 'No reviewed subtitles go for it.'}",
                level="warn", topic=t.id, lang="zh"))

    if _has(want, "images") or _has(want, "diagrams"):
        diagrams = xl.text_diagrams(t) if en.is_file() else []
        texts = {d for d, _ in diagrams}
        if _has(want, "diagrams") and any(phrases for _, phrases in diagrams):
            add(Entry(None, xl.diagrams_file(t, diagrams).encode("utf-8"), _topic_name(t, nested, xl.DIAGRAMS_SUFFIX, f"{t.id}{xl.DIAGRAMS_SUFFIX}"),
                      m, t.id, f"{t.id}{xl.DIAGRAMS_SUFFIX}", {"format": xl.DIAGRAMS_FORMAT}))
        for rel in t.slide_images() if en.is_file() else []:
            inner = rel.removeprefix("assets/")
            if rel.lower().endswith(".svg") and inner not in texts:
                env.diagnostics.append(Diagnostic("XL_DIAGRAM_NO_TEXT", f"{rel} has no live text, so it goes as an image for "
                                                  "the translator to edit.", topic=t.id, file=rel,
                                                  hint="Have Claude redraw it with every word as SVG <text> to send its words instead."))
            if _has(want, "images"):
                name = f"{t.id}{xl.IMAGES_SUFFIX}/{inner}"
                add(Entry(t.dir / rel, None, f"{t.module}/{t.unit}/{t.code}/{name}" if nested else name, m, t.id, name))


def _module_docs(root: Path, module: str, unit: str | None, want: Want, nested: bool, plan: Plan, env: Envelope) -> None:
    mdir = root / module
    if not mdir.is_dir():
        return
    add = plan.entries.append
    problems: dict[str, int] | None = None

    def content(rel: str) -> None:
        nonlocal problems
        if not (mdir / rel).is_file():
            return
        add(Entry(mdir / rel, None, _content_name(module, rel, nested), module))
        # An assessment or additional document with validation errors still goes, but says so:
        # the translator would be working from a document that is about to change.
        if re.search(r"(^|/)(assignment-\d+|activity|extra-[^/]+)\.md$", rel) and not rel.endswith(".zh.md"):
            if problems is None:
                from .commands.validate import module_documents
                diags = module_documents(Target(root, mdir, "module", module, [module], [], []))
                problems = {}
                for d in diags:
                    if d.level == "error" and d.file:
                        problems[d.file] = problems.get(d.file, 0) + 1
            if problems.get(f"{module}/{rel}"):
                env.diagnostics.append(Diagnostic("XL_NOT_READY", f"{module}/{rel} has {problems[f'{module}/{rel}']} validation "
                                                  "error(s); it goes as it is.", level="warn", file=f"{module}/{rel}", lang="zh"))

    unit_dirs = [mdir / unit] if unit else sorted(d for d in mdir.glob("U[0-9][0-9]") if d.is_dir())
    if unit is None:
        if _has(want, "coursemap"):
            content("course-map.md")
            content("assets.md")
        if _has(want, "readinglist"):
            content("reading-list.md")
    for lang in LANGS:
        sfx = ".md" if lang == "en" else ".zh.md"
        if _has(want, "assessments", lang):
            if unit is None:
                for f in sorted(mdir.glob("assignment-*.md")):
                    if re.fullmatch(rf"assignment-\d+{re.escape(sfx)}", f.name):
                        content(f.name)
            for d in unit_dirs:
                content(f"{d.name}/activity{sfx}")
        if _has(want, "extras", lang):
            dirs = ([mdir] if unit is None else []) + unit_dirs
            for d in dirs:
                for f in sorted(d.glob("extra-*.md")):
                    english = f.name if lang == "en" else (f.name[:-len(".zh.md")] + ".md" if f.name.endswith(".zh.md") else "")
                    if EXTRA_DOC_RE.match(english):
                        content(f.relative_to(mdir).as_posix())
    build = mdir / "build"
    if _has(want, "qti"):
        for f in sorted((build / "qti").glob(f"{module}-{unit or 'U*'}-quiz.zip")):
            add(Entry(f, None, f"{module}/build/qti/{f.name}" if nested else f.name, module))
    for lang in LANGS:
        if not _has(want, "doc_pdf", lang):
            continue
        for f in sorted(build.glob("*.pdf")):
            is_zh = f.stem.endswith("-zh")
            if is_zh != (lang == "zh"):
                continue
            if unit is not None and not f.name.startswith(f"{unit}-"):
                continue
            add(Entry(f, None, f"{module}/build/{f.name}" if nested else f"{module}-{f.name}", module))


def build(target: Target, want: Want, nested: bool, env: Envelope, state_entries) -> Plan:
    """Every entry a request brings for this scope, in a stable order: each module's
    documents, then each topic's files, then (whole programme) the backup state."""
    plan = Plan()
    unit = target.rel.split("/")[1] if target.level in ("unit", "topic") else None
    for module in target.modules:
        _module_docs(target.root, module, unit, want, nested, plan, env)
    for t in target.topics:
        if t.dir.is_dir():
            _topic_entries(t, want, nested, plan, env)
    if _has(want, "state"):
        plan.entries.extend(state_entries())
    return plan


# -- what an import leaves alone ------------------------------------------------------------------

_DERIVED = [
    re.compile(r"(^|/)[A-Z]{2}\d{4}-U\d{2}-T\d{2}-slides-(en|zh)/[^/]+\.png$"),  # rendered slides (flat)
    re.compile(r"(^|/)slides-(en|zh)/[^/]+\.png$"),                             # rendered slides (nested)
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.)?deck\.(en|zh)\.pdf$"),
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.)?(en|zh)\.delivery\.srt$|(^|/)delivery\.(en|zh)\.srt$"),
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.)?(composed|draft)[^/]*\.mp4$"),
    re.compile(r"(^|/)[A-Z]{2}\d{4}-U\d{2}-quiz\.zip$"),
    re.compile(r"(^|/)([A-Z]{2}\d{4}-)?(assignment-\d+|U\d{2}-activity|map|course-map|reading-list)(-zh)?\.pdf$"),
    # Ours, for the translator's context; never placed back.
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.)?(outdated\.)?handout\.en\.pdf$"),
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.en\.srt|reviewed\.en\.srt)$"),
    re.compile(r"(^|/)([A-Z]{2}\d{4}-U\d{2}-T\d{2}\.)?slides\.md$"),
    re.compile(r"(^|/)[A-Z]{2}\d{4}-U\d{2}-T\d{2}\.diagrams\.md$"),
]


def is_derived(rel: str) -> bool:
    """A file an export makes for people (a rendered slide, a PDF, a finished video) or sends
    the translator for context: an import leaves it alone rather than calling it unknown."""
    rel = PurePosixPath(rel).as_posix()
    return any(rx.search(rel) for rx in _DERIVED)


def prune_exports(root: Path, max_age_s: float = 86400) -> None:
    """Zips (and batch folders) older than a day in transfer/exports and translation/exports:
    an export downloads straight away, so nothing needs to keep them."""
    import shutil
    import time
    cutoff = time.time() - max_age_s
    for d in (root / "transfer" / "exports", root / "translation" / "exports"):
        if not d.is_dir():
            continue
        for p in d.iterdir():
            try:
                if p.stat().st_mtime < cutoff:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            except OSError:
                pass
