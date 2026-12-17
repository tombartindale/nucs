"""Topic state from the filesystem alone: stage, staleness, blockers, next step.

Every stage is decided by files on disk and step result files in build/. Nothing
is remembered anywhere else. Stale (outputs older than inputs) and blocked (a
person is needed) are separate axes from the stage and are never collapsed into it.

Reads stat information and the small JSON step results only. Never opens media,
so it stays fast across a whole programme and never triggers a cloud download.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import coursemap, diagram, fsutil, reviewfile, runner, storage
from .codes import SHEET_CODES
from .commands.bumpers import title_unchanged
from .config import Config, load, load_theme, resolve_theme_name
from .envelope import Diagnostic, Fail
from .tree import DEFAULT_LAYOUT, Topic, scan_topic

STAGES = {
    "en": ["planned", "drafted", "validated", "rendered", "recorded", "cued", "packaged"],
    "zh": ["not_sent", "out_for_translation", "returned", "parity_checked", "rendered", "packaged"],
}
STEPS = ["validate", "render", "cues", "subtitles", "compose", "package"]

# Which earlier steps each step checks before running (runner.require_step).
UPSTREAM = {
    ("render", "en"): [("validate", "en")],
    ("cues", "en"): [("validate", "en")],
    ("subtitles", "en"): [("cues", "en")],
    ("compose", "en"): [("render", "en"), ("cues", "en")],
    ("package", "en"): [("validate", "en"), ("render", "en"), ("cues", "en"), ("subtitles", "en"), ("compose", "en")],
    ("render", "zh"): [("validate", "zh")],
    ("subtitles", "zh"): [("validate", "zh")],
    ("compose", "zh"): [("render", "zh")],
    ("package", "zh"): [("validate", "zh"), ("render", "zh"), ("subtitles", "zh"), ("compose", "zh"), ("package", "en")],
}


def _iso(t: float | None) -> str | None:
    if t is None:
        return None
    return _dt.datetime.fromtimestamp(t, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def translation_export_reasons(en_steps: dict[str, dict[str, Any]], srt_exists: bool, unreviewed: int) -> list[str]:
    """The three-part gate for whether the English side is ready to hand to a translator.
    Shared by TopicState._mandarin's `next` and `bcn translation --export`'s accept/reject
    check, so the two can never again disagree about what "ready" means."""
    reasons = []
    validate = en_steps.get("validate", {})
    if not validate.get("ok") or not validate.get("fresh"):
        reasons.append("the English has not passed validate")
    subs = en_steps.get("subtitles", {})
    if not (subs.get("ok") and subs.get("fresh")) or not srt_exists:
        reasons.append("the English SRT has not been through bcn subtitles")
    if unreviewed:
        reasons.append(f"{unreviewed} suspected mis-transcriptions are unreviewed; the translator would inherit them")
    return reasons


@dataclass
class FileInfo:
    path: Path
    exists: bool
    mtime: float | None = None
    size: int | None = None
    hydration: str = "unknown"

    @classmethod
    def of(cls, p: Path) -> "FileInfo":
        try:
            st = p.stat()
        except OSError:
            ptr = storage.read_pointer(p)
            m = fsutil.mtime(p) if ptr else None
            if ptr and m is not None:
                return cls(p, True, m, storage.size(p), "local")  # in the bucket: nothing to hydrate
            return cls(p, False)
        return cls(p, True, st.st_mtime, st.st_size, fsutil.hydration(p, st))


@dataclass
class Step:
    name: str
    lang: str
    env: dict[str, Any] | None
    mtime: float | None
    inputs_newest: float | None

    @property
    def exists(self) -> bool:
        return self.env is not None

    @property
    def ok(self) -> bool:
        return bool(self.env and self.env.get("ok"))

    @property
    def fresh(self) -> bool:
        if self.mtime is None:
            return False
        return self.inputs_newest is None or self.mtime >= self.inputs_newest

    @property
    def result(self) -> dict[str, Any]:
        return ((self.env or {}).get("results") or [{}])[0]

    @property
    def delivered(self) -> bool:
        """compose only: ok, fresh, and not --draft, so package can act on it."""
        return self.ok and self.fresh and self.result.get("mode") != "draft"

    def errors(self) -> list[dict[str, Any]]:
        return [d for d in (self.env or {}).get("diagnostics", []) if d.get("level") == "error"]


@dataclass
class ModuleContext:
    root: Path
    module: str
    cfg: Config
    course_map: coursemap.CourseMap
    assets: list[coursemap.AssetRequest]
    theme_newest: float | None


_modules: dict[tuple[Path, str], ModuleContext] = {}


def module_context(root: Path, module: str) -> ModuleContext:
    key = (root, module)
    if key not in _modules:
        cfg = load(root, root / module)
        cm = coursemap.load_course_map(root / module, cfg["documents"]["course_map_headings"])
        try:
            theme = load_theme(root, resolve_theme_name(cfg, None))
            theme_newest = fsutil.newest(theme.files())
        except Fail:
            theme_newest = None
        _modules[key] = ModuleContext(root, module, cfg, cm, coursemap.load_assets(root / module), theme_newest)
    return _modules[key]


@dataclass
class LangState:
    lang: str
    stage: str
    stage_index: int
    stale: bool = False
    stale_steps: list[str] = field(default_factory=list)
    blocked: bool = False
    blockers: list[dict[str, Any]] = field(default_factory=list)
    next: str | None = None
    complete: bool = False
    counts: dict[str, int] = field(default_factory=lambda: {"error": 0, "warn": 0, "info": 0})
    steps: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "stage": self.stage, "stage_index": self.stage_index, "stages": STAGES[self.lang],
            "stale": self.stale, "stale_steps": self.stale_steps, "blocked": self.blocked,
            "blockers": self.blockers, "next": self.next, "complete": self.complete,
            "diagnostics": self.counts, "steps": self.steps,
        }


class TopicState:
    def __init__(self, t: Topic, ctx: ModuleContext) -> None:
        self.t = t
        self.ctx = ctx
        self.files: dict[str, FileInfo] = {}
        self.steps: dict[tuple[str, str], Step] = {}
        self.scan: list[Diagnostic] = []
        self.pngs: dict[str, list[Path]] = {}

    # -- file facts -----------------------------------------------------------------
    def f(self, key: str, p: Path) -> FileInfo:
        if key not in self.files:
            self.files[key] = FileInfo.of(p)
        return self.files[key]

    def step(self, name: str, lang: str, inputs: list[FileInfo]) -> Step:
        k = (name, lang)
        if k not in self.steps:
            p = self.t.step_file(name, lang)
            fi = self.f(f"build/{p.name}", p)
            env = fsutil.read_json(p) if fi.exists else None
            newest = max((i.mtime for i in inputs if i.exists and i.mtime), default=None)
            step = Step(name, lang, env, fi.mtime, newest)
            # A step that refused to run because an earlier step had not passed says nothing
            # about the topic once that earlier step has run again: treat it as out of date.
            if env and not env.get("ok"):
                codes = {d.get("code") for d in step.errors()}
                if codes == {"STEP_PREREQUISITE"}:
                    for up_name, up_lang in UPSTREAM.get(k, []):
                        up = self.t.step_file(up_name, up_lang)
                        up_m = self.f(f"build/{up.name}", up).mtime
                        if up_m and fi.mtime and up_m > fi.mtime:
                            step.inputs_newest = float("inf")
                            break
            self.steps[k] = step
        return self.steps[k]

    def _slide_images(self) -> list[dict[str, Any]]:
        try:
            images = self.t.slide_images()
        except (OSError, UnicodeDecodeError):
            return []  # an unreadable topic.md: validate says why
        # "text": a diagram drawn as SVG with live text, whose words travel for translation
        # (bcn translation's <topic_id>.diagrams.md) rather than the image itself.
        # "needed": it must have a Mandarin version before the Mandarin slides are finished
        # (Topic.image_needs_translation); only an all-figures diagram does not.
        return [{"path": rel, "translated": self.t.asset(rel, "zh") != self.t.dir / rel,
                 "text": rel.lower().endswith(".svg") and diagram.has_text((self.t.dir / rel).read_bytes()),
                 "needed": self.t.image_needs_translation(rel)} for rel in images]

    def _images_missing(self) -> list[str]:
        try:
            return self.t.images_missing("zh")
        except (OSError, UnicodeDecodeError):
            return []

    def compute(self) -> dict[str, Any]:
        t = self.t
        mt = self.ctx.course_map.find(t.unit, t.code)
        has_dir = t.dir.is_dir()
        self.scan = scan_topic(t) if has_dir else []
        src = self.f("topic.md", t.src("en"))
        zsrc = self.f("topic.zh.md", t.src("zh"))
        video = self.f("edit/master.mp4", t.video)
        srt = self.f("edit/master.srt", t.srt("en"))
        zsrt = self.f("edit/master.zh.srt", t.srt("zh"))
        prog = self.f("programme.toml", t.root / "programme.toml")
        review = self.f("review.json", t.review_file)
        xl = self.f("translation.json", t.translation_file)
        for lang in ("en", "zh"):
            self.pngs[lang] = t.slide_pngs(lang)

        en = self._english(src, video, srt, prog, review, mt is not None)
        unreviewed = self._unreviewed()
        zh = self._mandarin(src, zsrc, srt, zsrt, prog, xl, en, unreviewed)
        return {
            "topic": t.id,
            "ok": True,
            "skipped": False,
            "module": t.module, "unit": t.unit, "code": t.code, "path": t.rel,
            "title": mt.title if mt else None,
            "minutes": mt.minutes if mt else None,
            "outcomes": mt.outcomes if mt else [],
            "in_course_map": mt is not None,
            "has_dir": has_dir,
            "hydration": self._hydration(),
            "unreviewed_mistranscriptions": unreviewed,
            # The images the English slides show, and which have a Mandarin version beside them
            # (assets/x.zh.png, from the translator), which render --lang zh draws instead.
            "slide_images": self._slide_images() if has_dir else [],
            # Filmed / edited, ticked by hand before the files arrive; not stages (see reviewfile).
            "marks": reviewfile.load(t)["marks"] if review.exists else {},
            "en": en.to_json(),
            "zh": zh.to_json(),
            "artifacts": self._artifacts(),
            # The programme's own active layout set (uniform across the whole programme: a
            # module.toml cannot override [compose] at all), so the UI can build its compose
            # layout checkboxes from real config instead of a hardcoded guess.
            "active_layouts": [
                {"name": name, "arrangement": lo["arrangement"], "width": lo["width"], "height": lo["height"]}
                for name in self.ctx.cfg["compose"]["default_layouts"]
                if (lo := self.ctx.cfg["compose"]["layouts"].get(name)) is not None
            ],
        }

    # -- English --------------------------------------------------------------------
    def _english(self, src: FileInfo, video: FileInfo, srt: FileInfo, prog: FileInfo, review: FileInfo,
                 in_map: bool) -> LangState:
        t = self.t
        st = LangState("en", "planned", 0)
        if not src.exists:
            st.next = "intake" if in_map else None
            if not in_map and self.t.dir.is_dir():
                st.blockers.append({"code": "DOC_TOPIC_NOT_IN_MAP", "message": "The topic directory is not in the course map."})
            self._asset_blockers(st)
            st.blocked = bool(st.blockers)
            return st
        pngs = [self.f(f"build/slides/en/{p.name}", p) for p in self.pngs["en"]]
        pdf = self.f("build/deck.en.pdf", t.deck_pdf("en"))
        cues_csv = self.f(f"build/{t.cues_csv.name}", t.cues_csv)
        subs = self.f(f"build/subtitles/{t.id}.en.srt", t.subtitle_out("en", "srt"))
        manifest = self.f("out/manifest.json", t.manifest("en"))
        theme_fi = FileInfo(Path("theme"), self.ctx.theme_newest is not None, self.ctx.theme_newest)

        validate = self.step("validate", "en", [src])
        render = self.step("render", "en", [src, theme_fi])
        cues = self.step("cues", "en", [src, srt, video, prog])
        subtitles = self.step("subtitles", "en", [srt, prog, src])
        compose = self.step("compose", "en", [video, cues_csv, subs, *pngs, *self._bumper_infos("en")])
        package = self.step("package", "en", [src, video, srt, cues_csv, *pngs, subs, prog])

        # A render from before render made the translator's handout has not made it yet; and one
        # whose handout is older than the script is not current either, whatever render.json
        # says (a render done on a runner before runners sent the handout back left the old
        # one in place). Either way the translation export leaves the handout out, so status
        # must call the render stale rather than show a handout the export will refuse.
        handout = self.f("build/handout.en.pdf", t.handout_pdf())
        if render.exists and render.ok and (not handout.exists or (handout.mtime or 0) < (src.mtime or 0)):
            render.inputs_newest = float("inf")

        # Hand-set boundaries and corrections are compared by value, not by review.json's mtime.
        rv = reviewfile.load(t) if review.exists else {"cue_overrides": {}, "transcripts": {}}
        cur_ov = {str(k): v for k, v in sorted(_overrides(rv).items())}
        if cues.exists and cues.result.get("overrides", {}) != cur_ov:
            cues.inputs_newest = float("inf")
        # cues runs on the SRT alone; once the video arrives (or goes), its SRT/video pair checks
        # need running, so a result from before then is out of date.
        if cues.exists and cues.result.get("video_checked", True) != video.exists:
            cues.inputs_newest = float("inf")
        cur_corr = sorted(k for k, v in rv["transcripts"].items() if v.get("decision") == "correct")
        if subtitles.exists and sorted(subtitles.result.get("corrections", [])) != cur_corr:
            subtitles.inputs_newest = float("inf")

        manifest_ok = manifest.exists and self._manifest_intact("manifest.json")
        exist = {
            "drafted": True,
            "validated": validate.ok,
            "rendered": render.ok and bool(pngs) and pdf.exists,
            "recorded": video.exists and srt.exists,
            "cued": cues_csv.exists,
            # Delivery requires a full (non-draft) compose, so package (and hence "packaged")
            # depends on it: compose.ok is a legitimate delivery gate, not scan noise.
            "packaged": manifest_ok and compose.delivered,
        }
        fresh = {
            "validated": validate.fresh,
            "rendered": render.fresh and all((p.mtime or 0) >= (src.mtime or 0) for p in pngs),
            "recorded": True,
            "cued": cues.fresh and (cues_csv.mtime or 0) >= max(src.mtime or 0, srt.mtime or 0, video.mtime or 0),
            "packaged": package.fresh and compose.fresh,
        }
        self._walk(st, exist, fresh)

        # Blockers: errors from step results that are still current, plus the tree itself.
        for s in (validate, render, cues, subtitles, compose, package):
            self._count(st, s)
        self._tree_blockers(st, [src, video, srt])
        self._asset_blockers(st)
        st.blocked = bool(st.blockers)

        # Next: the first step whose result is missing, failed or stale. The subtitle side (cues,
        # subtitles, and from there sending for translation) needs only validate and the SRT, not
        # render or the video, so once the SRT is in it comes first. compose needs render and the
        # video, so render and the wait for the edit sit before it.
        order: list[tuple[str, Step | None, FileInfo | None]] = [
            ("validate", validate, None),
            *([("cues", cues, None), ("subtitles", subtitles, None)] if srt.exists else []),
            ("render", render, None), ("await_subtitles", None, srt), ("await_video", None, video),
            ("compose", compose, None), ("package", package, None)]
        st.next = None
        for name, s, needs in order:
            if s is None:
                if needs is not None and not needs.exists:
                    st.next = name
                    break
                continue
            if name == "compose":
                if not s.delivered:
                    st.next = name
                    break
                continue
            if not (s.ok and s.fresh):
                st.next = name
                break
        st.complete = st.stage == "packaged" and not st.stale and not st.blocked and st.next is None
        st.steps = self._steps_json("en")
        return st

    # -- Mandarin -------------------------------------------------------------------
    def _mandarin(self, src: FileInfo, zsrc: FileInfo, srt: FileInfo, zsrt: FileInfo, prog: FileInfo,
                  xl: FileInfo, en: LangState, unreviewed: int) -> LangState:
        t = self.t
        st = LangState("zh", "not_sent", 0)
        record = fsutil.read_json(t.translation_file) if xl.exists else None
        exported = bool(record and record.get("exports"))
        returned = zsrc.exists and zsrt.exists
        video = self.f("edit/master.mp4", t.video)
        pngs = [self.f(f"build/slides/zh/{p.name}", p) for p in self.pngs["zh"]]
        zsubs = self.f(f"build/subtitles/{t.id}.zh.srt", t.subtitle_out("zh", "srt"))
        manifest = self.f("out/manifest.zh.json", t.manifest("zh"))
        en_manifest = self.f("out/manifest.json", t.manifest("en"))
        theme_fi = FileInfo(Path("theme"), self.ctx.theme_newest is not None, self.ctx.theme_newest)

        validate = self.step("validate", "zh", [zsrc, src])
        subtitles = self.step("subtitles", "zh", [zsrt, srt, prog])
        # The Mandarin slides draw each image's Mandarin version once it is in (Topic.asset), so
        # one arriving after the render puts it, and everything built from it, out of date.
        try:
            images = [self.f(rel_zh, t.dir / rel_zh) for rel_zh in
                      (str(t.asset(rel, "zh").relative_to(t.dir)) for rel in t.slide_images())] if t.dir.is_dir() else []
        except (OSError, UnicodeDecodeError):
            images = []
        missing = self._images_missing() if t.dir.is_dir() else []
        render = self.step("render", "zh", [zsrc, theme_fi, *images])
        # Mandarin's compose builds its own delivered video from the shared presenter footage.
        compose = self.step("compose", "zh", [video, zsubs, *pngs, *self._bumper_infos("zh")])
        package = self.step("package", "zh", [zsrc, zsrt, *pngs, zsubs, en_manifest])

        exist = {
            "out_for_translation": exported or returned,
            "returned": returned,
            "parity_checked": validate.ok and subtitles.ok,
            # Not rendered while any slide still shows an English image waiting for its Mandarin.
            "rendered": render.ok and bool(pngs) and not missing,
            "packaged": manifest.exists and self._manifest_intact("manifest.zh.json")
                        and compose.delivered and not missing,
        }
        fresh = {
            "out_for_translation": True,
            # A translation of an older script is itself stale.
            "returned": (zsrc.mtime or 0) >= (src.mtime or 0) or not returned,
            "parity_checked": validate.fresh and subtitles.fresh,
            "rendered": render.fresh,
            "packaged": package.fresh and compose.fresh,
        }
        self._walk(st, exist, fresh)
        for s in (validate, subtitles, render, compose, package):
            self._count(st, s)
        self._tree_blockers(st, [zsrc, zsrt] if returned else [])
        st.blocked = bool(st.blockers)

        reasons = translation_export_reasons(en.steps, t.subtitle_out("en", "srt").is_file(), unreviewed)
        if not returned:
            if exported:
                st.next = "await_translation"
            # Only the English SRT is needed (through cues and subtitles, which the reasons
            # cover); the video can arrive later, since the translator works from the SRT.
            elif srt.exists and not reasons:
                st.next = "translation_export"
            else:
                st.next = None  # not ready to send
        else:
            st.next = None
            if not fresh["returned"] and not reasons:
                st.next = "translation_export"
            else:
                for name, s in (("validate", validate), ("subtitles", subtitles), ("render", render),
                                ("compose", compose), ("package", package)):
                    if name == "render" and missing:
                        st.next = "translate_images"
                        break
                    if name == "compose":
                        if not s.delivered:
                            st.next = name
                            break
                        continue
                    if not (s.ok and s.fresh):
                        st.next = name
                        break
        st.complete = st.stage == "packaged" and not st.stale and not st.blocked and st.next is None
        st.steps = self._steps_json("zh")
        return st

    # -- shared -----------------------------------------------------------------------
    def _walk(self, st: LangState, exist: dict[str, bool], fresh: dict[str, bool]) -> None:
        """Stage is the furthest stage reached with every earlier stage also reached.

        English starts at drafted (this is only called once topic.md exists);
        Mandarin starts at not_sent. Staleness is recorded for every stage reached.
        """
        stages = STAGES[st.lang]
        idx = 1 if st.lang == "en" else 0
        for i in range(idx + 1, len(stages)):
            name = stages[i]
            if not exist.get(name, False):
                break
            idx = i
            if not fresh.get(name, True):
                st.stale = True
                st.stale_steps.append(name)
        st.stage = stages[idx]
        st.stage_index = idx

    # A step that refused because an input or an earlier step is not there yet is waiting,
    # not blocked: the next step already says what is missing. Only real problems block.
    NOT_READY = {"STEP_PREREQUISITE", "FS_MISSING"}

    def _count(self, st: LangState, s: Step) -> None:
        if not s.exists or not s.fresh:
            return
        for d in (s.env or {}).get("diagnostics", []):
            lvl = d.get("level", "info")
            if lvl == "error" and d.get("code") in self.NOT_READY:
                continue
            st.counts[lvl] = st.counts.get(lvl, 0) + 1
            if lvl == "error":
                st.blockers.append({"code": d.get("code"), "message": d.get("message"), "step": s.name, "slide": d.get("slide")})

    def _tree_blockers(self, st: LangState, inputs: list[FileInfo]) -> None:
        for d in self.scan:
            if d.level == "error":
                st.blockers.append({"code": d.code, "message": d.message, "file": d.file})
                st.counts["error"] += 1
        for fi in inputs:
            if fi.exists and fi.hydration == "cloud":
                rel = str(fi.path.relative_to(self.t.dir))
                st.blockers.append({"code": "FS_NOT_HYDRATED", "message": f"{rel} is cloud-only.", "file": rel})

    def _asset_blockers(self, st: LangState) -> None:
        for a in self.ctx.assets:
            if a.outstanding and self.t.id in a.topics:
                st.blockers.append({"code": "QA_ASSET_OUTSTANDING", "message": f"Asset request '{a.asset}' is {a.status}.",
                                    "file": f"{self.t.module}/assets.md"})

    @staticmethod
    def _step_counts(s: Step) -> dict[str, int]:
        """This step's own error/warn findings, so a UI can say which step a warning came from."""
        out = {"error": 0, "warn": 0}
        for d in (s.env or {}).get("diagnostics", []):
            if d.get("level") in out and not (d.get("level") == "error" and d.get("code") in TopicState.NOT_READY):
                out[d["level"]] += 1
        return out

    def _steps_json(self, lang: str) -> dict[str, dict[str, Any]]:
        out = {}
        for (name, l), s in self.steps.items():
            if l != lang:
                continue
            out[name] = {"exists": s.exists, "ok": s.ok if s.exists else None, "fresh": s.fresh if s.exists else None,
                         "time": _iso(s.mtime), "skipped": s.result.get("skipped") if s.exists else None,
                         "draft": (s.result.get("mode") == "draft") if s.exists else None,
                         "counts": self._step_counts(s) if s.exists else None,
                         "slides_to_place": self._slides_to_place(s) if name == "cues" and lang == "en" else None}
        return out

    @staticmethod
    def _slides_to_place(s: Step) -> int | None:
        """cues only: when its run failed on slide timings alone (subtitles and translation can go
        ahead, compose cannot), how many slides need a break placed; else None."""
        if not s.exists or s.ok or not runner.passed(s.env or {}, SHEET_CODES):
            return None
        return len({d.get("slide") for d in s.errors() if d.get("slide") is not None})

    def _manifest_intact(self, name: str) -> bool:
        """Shallow: every listed file exists at its recorded size. --verify checks hashes."""
        m = fsutil.read_json(self.t.out / name)
        if not m:
            return False
        for f in m.get("files", []):
            fi = self.f(f"out/{f['name']}", self.t.out / f["name"])
            if not fi.exists or fi.size != f.get("bytes"):
                return False
        return True

    def _unreviewed(self) -> int:
        cues = self.steps.get(("cues", "en"))
        if not cues or not cues.exists or not cues.fresh:
            return 0
        report = fsutil.read_json(self.t.cues_report) or {}
        decided = reviewfile.load(self.t)["transcripts"] if self.t.review_file.is_file() else {}
        return sum(1 for d in report.get("divergences", []) if d.get("kind") == "mistranscription" and d.get("id") not in decided)

    def _hydration(self) -> str:
        states = {fi.hydration for fi in self.files.values() if fi.exists}
        if "cloud" in states:
            return "cloud" if states == {"cloud"} else "partial"
        return "local" if states else "unknown"

    def _bumper_paths(self, lang: str) -> list[tuple[str, Path]]:
        """Every bumper still and clip the programme needs for this language: one set per
        distinct frame size among [compose].default_layouts (the programme's own active
        layouts, not the full [compose.layouts] catalog), as bcn bumpers builds them."""
        t = self.t
        ws = self.ctx.cfg["compose"]["layouts"][DEFAULT_LAYOUT]
        active_layouts = [self.ctx.cfg["compose"]["layouts"][name] for name in self.ctx.cfg["compose"]["default_layouts"]]
        extra_res = sorted({f"{lo['width']}x{lo['height']}" for lo in active_layouts
                            if (lo["width"], lo["height"]) != (ws["width"], ws["height"])})
        out: list[tuple[str, Path]] = []
        for res in (None, *extra_res):
            out += [("bumper_card", t.bumper_card("intro", lang, res)), ("bumper_card", t.bumper_card("outro", lang, res)),
                    ("bumper", t.bumper("intro", lang, res)), ("bumper", t.bumper("outro", lang, res))]
        return out

    def _bumper_infos(self, lang: str) -> list[FileInfo]:
        """The bumper clips compose draws on, so rebuilding them makes a composed video stale."""
        return [self.f(str(p.relative_to(self.t.dir)), p) for kind, p in self._bumper_paths(lang) if kind == "bumper"]

    def _artifacts(self) -> list[dict[str, Any]]:
        t = self.t
        rows = []

        def add(key: str, p: Path, lang: str | None, stale: bool | None = None, kind: str = "file") -> None:
            fi = self.f(key, p)
            rows.append({"key": key, "path": str(p.relative_to(t.root)), "lang": lang, "kind": kind, "exists": fi.exists,
                         "bytes": fi.size, "mtime": _iso(fi.mtime), "hydration": fi.hydration if fi.exists else None,
                         "stale": stale if fi.exists else None})

        def bumpers(lang: str) -> None:
            # Only the title shows on a bumper: other edits to the script leave it current.
            src = 0 if title_unchanged(t, lang) else (fsutil.mtime(t.src(lang)) or 0)
            for kind, p in self._bumper_paths(lang):
                add(str(p.relative_to(t.dir)), p, lang, (fsutil.mtime(p) or 0) < src if storage.present(p) else None, kind=kind)

        def stale_of(step: str, lang: str) -> bool | None:
            s = self.steps.get((step, lang))
            return (not s.fresh) if s and s.exists else None

        # Every layout the programme actually produces beside the default (which keeps its own
        # unsuffixed build/composed.mp4 / build/draft.mp4 rows below) — not the full
        # [compose.layouts] catalog, and not shown unless a compose run actually selected it
        # (add()'s rows are hidden by the UI when they don't exist, same as bumpers/scripts).
        extra_layouts = [name for name in self.ctx.cfg["compose"]["default_layouts"] if name != DEFAULT_LAYOUT]

        def layout_videos(lang: str) -> None:
            for name in extra_layouts:
                cp = t.composed(lang, name)
                add(str(cp.relative_to(t.dir)), cp, lang, stale_of("compose", lang), kind="composed")
                dp = t.draft(lang, name)
                add(str(dp.relative_to(t.dir)), dp, lang, stale_of("compose", lang), kind="draft")

        add("topic.md", t.src("en"), "en", kind="source")
        add("edit/master.mp4", t.video, "en", kind="source")
        add("edit/master.srt", t.srt("en"), "en", kind="source")
        add("review.json", t.review_file, None, kind="source")
        for step in ("validate", "render", "cues", "subtitles", "compose", "package"):
            add(f"build/{step}.json", t.step_file(step, "en"), "en", stale_of(step, "en"), kind="result")
        add("build/deck.en.pdf", t.deck_pdf("en"), "en", stale_of("render", "en"), kind="deck")
        add("build/handout.en.pdf", t.handout_pdf(), "en", stale_of("render", "en"), kind="handout")
        script_stale = None
        if (t.build / "script.en.pdf").is_file():
            script_stale = (fsutil.mtime(t.build / "script.en.pdf") or 0) < (fsutil.mtime(t.src("en")) or 0)
        for ext in ("pdf", "html", "txt"):
            add(f"build/script.en.{ext}", t.build / f"script.en.{ext}", "en", script_stale, kind="script")
        bumpers("en")
        rows.append({"key": "build/slides/en", "path": str(t.slides_dir("en").relative_to(t.root)), "lang": "en", "kind": "slides",
                     "exists": bool(self.pngs["en"]), "count": len(self.pngs["en"]), "stale": stale_of("render", "en") if self.pngs["en"] else None,
                     "mtime": _iso(max((fsutil.mtime(p) or 0 for p in self.pngs["en"]), default=None)) if self.pngs["en"] else None,
                     "hydration": None, "bytes": None})
        add(f"build/{t.cues_csv.name}", t.cues_csv, "en", stale_of("cues", "en"), kind="cues")
        add("build/cues-report.json", t.cues_report, "en", stale_of("cues", "en"), kind="report")
        add(f"build/subtitles/{t.id}.en.srt", t.subtitle_out("en", "srt"), "en", stale_of("subtitles", "en"), kind="subtitles")
        add("build/composed.mp4", t.composed("en"), "en", stale_of("compose", "en"), kind="composed")
        add(f"build/subtitles/{t.id}.en.delivery.srt", t.composed_srt("en"), "en", stale_of("compose", "en"), kind="composed_subtitles")
        add("build/draft.mp4", t.draft("en"), "en", stale_of("compose", "en"), kind="draft")
        layout_videos("en")
        add("out/manifest.json", t.manifest("en"), "en", stale_of("package", "en"), kind="package")
        add("translation.json", t.translation_file, "zh", kind="source")
        add("topic.zh.md", t.src("zh"), "zh", kind="source")
        add("edit/master.zh.srt", t.srt("zh"), "zh", kind="source")
        for step in ("validate", "subtitles", "render", "compose", "package"):
            add(f"build/{step}.zh.json", t.step_file(step, "zh"), "zh", stale_of(step, "zh"), kind="result")
        rows.append({"key": "build/slides/zh", "path": str(t.slides_dir("zh").relative_to(t.root)), "lang": "zh", "kind": "slides",
                     "exists": bool(self.pngs["zh"]), "count": len(self.pngs["zh"]), "stale": stale_of("render", "zh") if self.pngs["zh"] else None,
                     "mtime": _iso(max((fsutil.mtime(p) or 0 for p in self.pngs["zh"]), default=None)) if self.pngs["zh"] else None,
                     "hydration": None, "bytes": None})
        add("build/composed.zh.mp4", t.composed("zh"), "zh", stale_of("compose", "zh"), kind="composed")
        add(f"build/subtitles/{t.id}.zh.delivery.srt", t.composed_srt("zh"), "zh", stale_of("compose", "zh"), kind="composed_subtitles")
        add("build/draft.zh.mp4", t.draft("zh"), "zh", stale_of("compose", "zh"), kind="draft")
        layout_videos("zh")
        bumpers("zh")
        add("out/manifest.zh.json", t.manifest("zh"), "zh", stale_of("package", "zh"), kind="package")
        return rows


def _overrides(rv: dict[str, Any]) -> dict[int, float]:
    out = {}
    for k, v in rv.get("cue_overrides", {}).items():
        try:
            out[int(k)] = reviewfile.parse_tc(v["timecode"])
        except (Fail, KeyError, ValueError, TypeError):
            continue
    return out


def all_topics(root: Path, modules: list[str], topics: list[Topic], level: str, rel: str) -> list[Topic]:
    """Topics on disk plus topics listed in the course map that have no directory yet (Planned)."""
    seen = {t.id for t in topics}
    out = list(topics)
    parts = rel.split("/") if rel != "." else []
    for m in modules:
        ctx = module_context(root, m)
        for mt in ctx.course_map.topics:
            if len(parts) >= 2 and mt.unit != parts[1]:
                continue
            if len(parts) >= 3 and mt.code != parts[2]:
                continue
            t = Topic(root, m, mt.unit, mt.code)
            if t.id not in seen:
                out.append(t)
                seen.add(t.id)
    return sorted(out, key=lambda t: t.id)
