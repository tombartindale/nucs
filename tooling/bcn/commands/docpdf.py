"""bcn docpdf: assignment briefs, unit activities and the published reading list as PDFs,
to share with collaborators.

Prints each in-scope assignment-N.md and unit activity.md the same way bcn coursemap prints
course-map.md: plain markdown to styled HTML, via the pinned Chrome. A quiz activity
(type: quiz) is rendered as its questions and options instead, the correct answer marked and
feedback shown — a reviewable copy for a collaborator, not the LMS package bcn qti makes.

Once a document has been translated (bcn translation), its .zh.md counterpart gets its own
PDF alongside the English one. The module's published reading list (reading-list.md, the
checked copy uploaded after bcn readinglist's extract) is printed the same way. Written to
<module>/build/assignment-<n>[-zh].pdf, <module>/build/<unit>-activity[-zh].pdf and
<module>/build/reading-list.pdf; skipped if already newer than its source, unless --force.

Every assignment brief's PDF ends with the programme's standard policy text: assignment-policy.md
at the programme root, edited on the Admin screen, so authors never copy it into a brief. Its
Mandarin version, assignment-policy.zh.md, is translated by hand and closes each Mandarin brief;
until it exists, or while it is older than the English, the Mandarin PDFs warn (and fall back to
the English text rather than print without the policy). A policy change reprints every brief.

Every brief's PDF also opens with the university's cover table and the module learning outcomes
it addresses (bcn/cover.py): the run's dates, tutor and so on from the English brief's front
matter, the outcomes' text from the course map. An empty cell prints as "Not set", with a warning.
"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

from .. import cover, fsutil, tools
from ..config import load, load_theme, resolve_theme_name
from ..coursemap import load_course_map, module_title
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..progress import run as run_proc
from ..quiz import parse_quiz
from ..tree import Target
from .coursemap import RENDERER_FILES, document_html, quiz_html

HELP = "assignment briefs, unit activities and the published reading list as PDFs"


def add_args(p: argparse.ArgumentParser) -> None:
    pass


def assignment_pdf_path(root: Path, module: str, name: str) -> Path:
    """name is "assignment-1.md" or "assignment-1.zh.md"."""
    stem = name[: -len(".md")]
    if stem.endswith(".zh"):
        stem = stem[: -len(".zh")] + "-zh"
    return root / module / "build" / f"{stem}.pdf"


def activity_pdf_path(root: Path, module: str, unit: str, lang: str) -> Path:
    return root / module / "build" / f"{unit}-activity{'-zh' if lang == 'zh' else ''}.pdf"


def reading_list_pdf_path(root: Path, module: str) -> Path:
    """The published reading list's PDF (not the extract, build/reading-list.md, which has none)."""
    return root / module / "build" / "reading-list.pdf"


POLICY_EN = "assignment-policy.md"
POLICY_ZH = "assignment-policy.zh.md"


def _body(lines: list[str]) -> list[str]:
    """lines without a leading front-matter block."""
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                return lines[i + 1:]
    return lines


def policy_for(root: Path, lang: str) -> tuple[Path | None, Diagnostic | None]:
    """The policy file to close a brief in lang, and a warning if the Mandarin one is missing
    (the English is used instead) or older than the English. (None, None) when the programme
    has no policy text at all. A blank file counts as absent: the Admin screen clears the
    policy by saving it empty, which keeps an mtime so a clear still reprints the briefs."""
    en, zh = root / POLICY_EN, root / POLICY_ZH

    def has_text(p: Path) -> bool:
        return p.is_file() and bool(p.read_text(encoding="utf-8-sig").strip())

    if not has_text(en):
        return None, None
    if lang != "zh":
        return en, None
    if not has_text(zh):
        return en, Diagnostic("DOCPDF_POLICY_UNTRANSLATED", f"{POLICY_ZH} does not exist yet, so this Mandarin brief ends with the English policy text.",
                              level="warn", file=POLICY_ZH, lang="zh",
                              hint="Have the policy text translated and save it on the Admin screen, then print the briefs again.")
    if fsutil.mtime(zh) < fsutil.mtime(en):  # type: ignore[operator]
        return zh, Diagnostic("DOCPDF_POLICY_ZH_OUTDATED", f"The English policy text has changed since {POLICY_ZH} was saved, so this Mandarin brief may state an old policy.",
                              level="warn", file=POLICY_ZH, lang="zh",
                              hint="Have the change translated and save it on the Admin screen, then print the briefs again.")
    return zh, None


def brief_inputs(root: Path, module: str, name: str) -> list[Path]:
    """What a brief's PDF is printed from besides the brief and the theme: the policy text,
    the course map (outcomes) and, for a Mandarin brief, the English one (its cover fields)."""
    return [root / POLICY_EN, root / POLICY_ZH, root / module / "course-map.md",
            root / module / name.replace(".zh.md", ".md")]


ASSIGNMENT_PREFIX = re.compile(r"^(?:assignment|assessment)\s*\d+\s*[—–:.-]?\s*", re.I)


def brief_title(src: Path) -> str | None:
    """A brief's title without an "Assignment 1 — " prefix: most modules have one assessment,
    and the header says which it is when there are more (brief_label)."""
    title = module_title(src)
    if title:
        title = ASSIGNMENT_PREFIX.sub("", title).strip() or title
    return title


def brief_label(module: str, src: Path) -> str:
    """The line above a brief's title: "KV7016 · Assessment brief", numbered when the module
    has more than one."""
    numbers = {p.name.split(".")[0] for p in src.parent.glob("assignment-*.md")}
    n = src.name.split(".")[0].removeprefix("assignment-")
    return f"{module} · Assessment {n} brief" if len(numbers) > 1 else f"{module} · Assessment brief"


def _with_cover(body: list[str], mdir: Path, module: str, src: Path, r: TopicResult) -> list[str]:
    """body with the cover table and outcomes put straight after its first heading. Both come
    from the English brief, a Mandarin brief's included."""
    english = src.with_name(src.name.replace(".zh.md", ".md"))
    values = cover.values_for(english)
    gaps = cover.missing(values)
    if gaps:
        r.diagnostics.append(Diagnostic("DOCPDF_COVER_INCOMPLETE", f"The cover prints 'Not set' for {', '.join(gaps)}.", level="warn",
                                        file=f"{module}/{english.name}",
                                        hint=f"Fill them in in the front matter of {english.name}."))
    cm = load_course_map(mdir)
    brief = english.read_text(encoding="utf-8-sig").splitlines() if english.is_file() else body
    lines = cover.cover_lines(values, module, module_title(mdir / "course-map.md"), brief_title(src), brief, cm.outcomes)
    at = next((i + 1 for i, line in enumerate(body) if line.startswith("# ")), 0)
    return body[:at] + [""] + lines + body[at:]


def _front_type(lines: list[str]) -> str:
    if lines and lines[0].strip() == "---":
        for line in lines[1:30]:
            if line.strip() == "---":
                break
            if line.strip().startswith("type:"):
                return line.split(":", 1)[1].strip().strip("'\"")
    return ""


def _print(page_html: str, out: Path, work_dir: Path, tl: tools.Tools, label: str) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        page = work_dir / "doc.html"
        page.write_text(page_html, encoding="utf-8")
        with fsutil.atomic_path(out) as tmp:
            code, _, err = run_proc([tl.node or "node", str(tools.NODE_DIR / "print.mjs"), str(page), str(tmp), label],
                                    env={"CHROME_PATH": tl.chrome or ""}, cwd=str(tools.NODE_DIR), timeout=180)
            if code != 0 or not tmp.stat().st_size:
                raise Fail("RENDER_FAILED", f"Printing {label} failed (exit {code}).", data={"stderr": err[-2000:]})
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    env.diagnostics.extend(target.diagnostics)
    for m in target.modules:
        mdir = target.root / m
        try:
            cfg = load(target.root, mdir)
            theme = load_theme(target.root, resolve_theme_name(cfg, args.theme))
            tl = tools.require(cfg, "marp", "chrome")
        except Fail as f:
            env.diagnostics.append(f.diagnostic)
            continue

        def render(rel: str, lang: str, out: Path, policy: bool = False) -> None:
            src = mdir / rel
            if not src.is_file():
                return
            r = TopicResult(f"{m}/{rel}", rel)
            env.results.append(r)
            policy_file, warning = policy_for(target.root, lang) if policy else (None, None)
            if warning:
                r.diagnostics.append(warning)
            inputs = [src, *RENDERER_FILES, *theme.files(), *theme.document_media()]
            if policy:
                # Both languages count: a Mandarin brief that fell back to the English policy
                # must reprint once the translation arrives. The cover reads the details file
                # and the course map's outcomes.
                inputs += brief_inputs(target.root, m, rel)
            if not args.force and fsutil.is_fresh([out], inputs):
                r.skipped = True
                r.extra["pdf"] = str(out.relative_to(target.root))
                return
            lines = src.read_text(encoding="utf-8-sig").splitlines()
            front_type = _front_type(lines)
            work = mdir / "build" / f".docpdf-{out.stem}"
            try:
                if front_type == "quiz":
                    quiz = parse_quiz(src, f"{m}/{rel}")
                    page_html = quiz_html(quiz, m, quiz.title, theme=theme, lang=lang)
                else:
                    body = _body(lines)
                    if policy:
                        body = _with_cover(body, mdir, m, src, r)
                    if policy_file:
                        body = body + [""] + _body(policy_file.read_text(encoding="utf-8-sig").splitlines())
                    title = brief_title(src) if policy else module_title(src)
                    if policy:
                        # The brief's own H1 ("Assignment 1 — X") gives way to the header's title.
                        at = next((k for k, line in enumerate(body) if line.startswith("# ")), None)
                        if at is not None:
                            body = body[:at] + [f"# {title}"] + body[at + 1:]
                    page_html = document_html(m, body, theme=theme, title=title, lang=lang,
                                              label=brief_label(m, src) if policy else None)
                    footer = f"{m} {title}" if title else f"{m} {rel}"
                if front_type == "quiz":
                    footer = f"{m} {quiz.title or rel}"
                _print(page_html, out, work, tl, footer)
            except Fail as f:
                r.diagnostics.append(f.diagnostic)
                r.ok = False
                return
            r.artifacts.append(Envelope.artifact_for(target.root, out, "docpdf"))
            r.extra["pdf"] = str(out.relative_to(target.root))

        if target.level in ("root", "module"):
            for a in sorted(mdir.glob("assignment-*.md")):
                lang = "zh" if a.name.endswith(".zh.md") else "en"
                render(a.name, lang, assignment_pdf_path(target.root, m, a.name), policy=True)
            render("reading-list.md", "en", reading_list_pdf_path(target.root, m))

        units = sorted({t.unit for t in target.topics if t.module == m})
        if target.level == "unit":
            units = [target.rel.split("/")[1]]
        elif target.level in ("root", "module"):
            units = sorted(p.parent.name for p in mdir.glob("U*/activity.md"))
        for u in units:
            for name, lang in ((f"{u}/activity.md", "en"), (f"{u}/activity.zh.md", "zh")):
                render(name, lang, activity_pdf_path(target.root, m, u, lang))
    if not env.results and not env.diagnostics:
        env.diagnostics.append(Diagnostic("DOCPDF_NOTHING", f"No assignment, activity or published reading list was found under {target.rel}.", level="info"))
