"""bcn coursemap: the module's course-map.md as a PDF, to share with collaborators.

Renders the markdown with markdown-it-py (CommonMark, plus tables) to styled HTML and
prints it with the pinned Chrome (the same tool bcn script uses). Written to
<module>/build/course-map.pdf; skipped if already newer than course-map.md.

document_html()/quiz_html() below are the same rendering, generalised, for
bcn docpdf's own assignment-N.md/activity.md PDFs — kept here rather than
duplicated there, since the CSS and theme/font-face plumbing (_font_stack,
font_faces_css) already lives in this file and in .bumpers.
"""

from __future__ import annotations

import argparse
import html
import re
import shutil
from pathlib import Path

from markdown_it import MarkdownIt

from .. import fsutil, tools
from ..config import load, load_theme, resolve_theme_name
from ..coursemap import load_course_map, module_title
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..progress import run as run_proc
from ..tree import Target
from .bumpers import _font_stack, font_faces_css

HELP = "the module's course map as a PDF"

CSS = """
@page { size: A4; }
html { -webkit-text-size-adjust: none; }
body { color: #111; margin: 0; }
header { border-bottom: 2px solid #222; padding-bottom: 10pt; margin-bottom: 18pt; }
header .row { display: flex; align-items: flex-start; justify-content: space-between; gap: 16pt; }
header .id { font-size: 11pt; color: #555; letter-spacing: .5pt; }
header h1 { font-size: 22pt; margin: 4pt 0 6pt; line-height: 1.2; font-weight: var(--title-weight); }
header img.logo { display: block; }
h2 { font-size: 15pt; margin: 20pt 0 8pt; break-after: avoid; page-break-after: avoid; }
h2:first-of-type { margin-top: 0; }
h3 { font-size: 12pt; margin: 14pt 0 6pt; break-after: avoid; page-break-after: avoid; }
main h1 { font-size: 18pt; margin: 24pt 0 10pt; break-after: avoid; page-break-after: avoid; }
p { font-size: 10.5pt; line-height: 1.5; margin: 0 0 8pt; orphans: 3; widows: 3; }
strong { font-weight: 700; }
em { font-style: italic; }
table { width: 100%; border-collapse: collapse; margin: 0 0 10pt; font-size: 9.5pt; }
th, td { border: 1px solid #ccc; padding: 4pt 6pt; text-align: left; vertical-align: top; }
th { background: #f0f0f0; font-weight: 600; }
ul, ol { margin: 0 0 10pt; padding-left: 18pt; font-size: 10pt; line-height: 1.45; }
li { margin: 0 0 4pt; }
ol.options { margin-bottom: 16pt; }
ol.options li.correct { font-weight: 600; }
ol.options .feedback { font-weight: 400; font-style: italic; color: #444; margin: 2pt 0 6pt; }
"""


_LINK_OK = re.compile(r"^(?:https?://|mailto:)", re.I)


def _markdown() -> MarkdownIt:
    """CommonMark with tables; raw HTML is escaped. A link to anything but http(s) or mailto
    (such as a TODO-…-URL placeholder not filled in yet) prints as its text alone."""
    md = MarkdownIt("commonmark", {"html": False}).enable("table")

    def link_open(self, tokens, idx, options, env):
        ok = _LINK_OK.match(tokens[idx].attrGet("href") or "")
        env.setdefault("links", []).append(bool(ok))
        return self.renderToken(tokens, idx, options, env) if ok else ""

    def link_close(self, tokens, idx, options, env):
        ok = env["links"].pop()
        return self.renderToken(tokens, idx, options, env) if ok else ""

    md.add_render_rule("link_open", link_open)
    md.add_render_rule("link_close", link_close)
    return md


MD = _markdown()

# The code that shapes a printed document: a PDF older than any of these is out of date, so a
# change in how documents print (or a new image) reprints them without --force.
RENDERER_FILES = [Path(__file__), Path(__file__).with_name("docpdf.py"), Path(__file__).parent.parent / "cover.py",
                  tools.NODE_DIR / "print.mjs"]


def _inline(text: str) -> str:
    return MD.renderInline(text, {})


def coursemap_html(module: str, title: str | None, lines: list[str], theme=None) -> str:
    return document_html(module, lines, theme=theme, heading="Course map", title=title)


def document_html(module: str, lines: list[str], theme=None, heading: str | None = None, title: str | None = None,
                  lang: str = "en", label: str | None = None) -> str:
    """Markdown (CommonMark plus tables) rendered to a styled, printable HTML page — shared by bcn coursemap (course-map.md) and bcn docpdf
    (assignment-N.md, a task's activity.md). heading is a generic label shown before an em
    dash and the title ("Course map — KV7015"); pass heading=None for a document whose own
    first-level heading is already a complete, self-describing title (an assignment brief,
    say "A research proposal") rather than a label needing a subject appended."""
    body = list(lines)
    if heading is None and title:
        # The page header already shows the title: don't print the document's own H1 again.
        at = next((k for k, line in enumerate(body) if line.strip()), None)
        if at is not None and re.match(r"^#\s+", body[at].strip()) and _strip_heading(body[at]) == title:
            del body[at]
    return _page(module, heading, title, MD.render("\n".join(body), {}), theme, lang, label)


def _strip_heading(line: str) -> str:
    return re.sub(r"^#{1,6}\s+", "", line.strip()).strip()


def _page(module: str, heading: str | None, title: str | None, body: str, theme=None, lang: str = "en",
          label: str | None = None) -> str:
    """The HTML page shell (doctype, head, header with id/title/logo) around already-built
    body HTML — shared by document_html and quiz_html, which differ only in how they turn
    their source (plain markdown, or a parsed Quiz) into that body."""
    theme_css = ""
    if theme:
        theme_css = font_faces_css(theme) + f"body {{ font-family: {_font_stack(theme.fonts[lang])}; }}\n" \
            f":root {{ --title-weight: {theme.title_weight}; }}\n"
    page_title = f"{module}{' — ' + title if title else ''}"
    logo = ""
    if theme and theme.document["logo"]:
        logo = f"<img class='logo' src='{theme.asset(theme.document['logo']).as_uri()}' alt='' style='height: {theme.document['logo_height']:.0f}pt'>"
    h1 = f"{html.escape(heading)}{' — ' + html.escape(title) if title else ''}" if heading else html.escape(title or module)
    return (f"<!doctype html><html lang='{lang}'><head><meta charset='utf-8'><title>{html.escape(page_title)}</title>"
            f"<style>{CSS}{theme_css}</style></head><body>"
            f"<header><div class='row'><div><div class='id'>{html.escape(label or module)}</div>"
            f"<h1>{h1}</h1></div>{logo}</div></header>"
            f"<main>{body}</main></body></html>")


def quiz_html(quiz, module: str, title: str | None, theme=None, lang: str = "en") -> str:
    """A unit's quiz (bcn qti's own parsed Quiz) rendered for print: every question's stem,
    its lettered options with the correct one marked the same way the source markdown marks
    it, and each option's feedback shown beneath it — for sharing the quiz, answers included,
    with a collaborator who shouldn't have to read raw markdown to review it."""
    parts: list[str] = []
    for q in quiz.questions:
        parts.append(f"<h2>{_inline(q.title)}</h2>")
        parts.extend(f"<p>{_inline(p)}</p>" for p in q.stem)
        parts.append("<ol class='options' type='a'>")
        for o in q.options:
            parts.append(f"<li class='{'correct' if o.correct else ''}'>{_inline(o.text)}{' ✔' if o.correct else ''}")
            if o.feedback:
                parts.append(f"<div class='feedback'>{_inline(o.feedback)}</div>")
            parts.append("</li>")
        parts.append("</ol>")
    return _page(module, None, title, "".join(parts), theme, lang)


def add_args(p: argparse.ArgumentParser) -> None:
    pass


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    for m in target.modules:
        rel = f"{m}/course-map.md"
        src = target.root / rel
        mdir = target.root / m
        r = TopicResult(m, m)
        if not src.is_file():
            r.diagnostics.append(Diagnostic("DOC_MISSING", f"{rel} does not exist.", file=rel))
            r.ok = False
            env.results.append(r)
            continue
        out = mdir / "build" / "course-map.pdf"
        try:
            cfg = load(target.root, mdir)
            theme = load_theme(target.root, resolve_theme_name(cfg, args.theme))
        except Fail as f:
            r.diagnostics.append(f.diagnostic)
            r.ok = False
            env.results.append(r)
            continue
        if not args.force and fsutil.is_fresh([out], [src, *RENDERER_FILES, *theme.files(), *theme.document_media()]):
            r.skipped = True
            r.extra["pdf"] = str(out.relative_to(target.root))
            env.results.append(r)
            continue
        try:
            tl = tools.require(cfg, "marp", "chrome")
            cm = load_course_map(mdir, cfg["documents"]["course_map_headings"])
            title = module_title(src)
            lines = src.read_text(encoding="utf-8-sig").splitlines()
            work = mdir / "build" / ".coursemap-pdf"
            work.mkdir(parents=True, exist_ok=True)
            try:
                page = work / "course-map.html"
                page.write_text(coursemap_html(m, title, lines, theme=theme), encoding="utf-8")
                with fsutil.atomic_path(out) as tmp:
                    code, _, err = run_proc([tl.node or "node", str(tools.NODE_DIR / "print.mjs"), str(page), str(tmp),
                                             f"{m} course map"], env={"CHROME_PATH": tl.chrome or ""},
                                            cwd=str(tools.NODE_DIR), timeout=180)
                    if code != 0 or not tmp.stat().st_size:
                        raise Fail("RENDER_FAILED", f"Printing the course map failed (exit {code}).", file=rel,
                                   data={"stderr": err[-2000:]})
            finally:
                shutil.rmtree(work, ignore_errors=True)
        except Fail as f:
            r.diagnostics.append(f.diagnostic)
            r.ok = False
            env.results.append(r)
            continue
        r.artifacts.append(Envelope.artifact_for(target.root, out, "coursemap"))
        r.extra["pdf"] = str(out.relative_to(target.root))
        r.diagnostics.extend(d for d in cm.diagnostics if d.level == "error")
        env.results.append(r)
