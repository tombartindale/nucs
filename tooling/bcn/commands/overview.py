"""bcn overview: a student-facing module overview, drafted from course-map.md.

The course map is written for the production team: it carries the interview notes behind
each topic, outcome coverage, and points flagged for the programme team. This keeps only
what a student needs to find their way around the module:

- the learning outcomes (as the course map names them);
- for each unit: its title, its Overview paragraph, its topic titles and
  its interactive element. Reading is left out: the published reading list covers it.

Production wording is trimmed with simple rules, so the result is a draft to check:
- an Interactive element is cut at ", targeting" or ", where" (what follows says what the
  quiz is designed to catch, which is for the team, not the student), and loses a leading
  "Activity:", since it is printed under an Activity label;
- video minutes (the Recording line, each topic's minutes) are left out.

Written to <module>/extra-module-overview.md: an additional document, so it goes out with
every translation export and comes back as extra-module-overview.zh.md (see tree.EXTRA_DOC_RE).
The draft is meant to be edited by hand once it is there, so an existing copy is never
replaced unless --force, and then the replaced version is kept in <module>/.history/.
"""

from __future__ import annotations

import argparse
import re

from .. import fsutil
from ..coursemap import CourseMap, load_course_map, module_title
from ..envelope import Diagnostic, Envelope, TopicResult
from ..tree import Target

HELP = "a student-facing module overview, drafted from the module map as an additional document"
OUT_NAME = "extra-module-overview.md"
KEEP_VERSIONS = 30

INTERACTIVE_CUT_RE = re.compile(r",\s+(?:targeting|where)\b.*$", re.IGNORECASE | re.DOTALL)
ACTIVITY_PREFIX_RE = re.compile(r"^activity\s*[:.—–-]\s*", re.IGNORECASE)


def add_args(p: argparse.ArgumentParser) -> None:
    pass


def student_interactive(text: str) -> str:
    text = INTERACTIVE_CUT_RE.sub("", text.strip()).rstrip(" .")
    text = ACTIVITY_PREFIX_RE.sub("", text)  # it is printed under an "Activity." label already
    return text[:1].upper() + text[1:] + "." if text else ""


def _unit_number(unit: str) -> int:
    return int(unit[1:])


def render(module: str, title: str | None, cm: CourseMap) -> str:
    lines = [f"# {module}{' — ' + title if title else ''} — Module overview", ""]
    if cm.units:
        lines += [f"This module has {len(cm.units)} unit{'s' if len(cm.units) != 1 else ''}.", ""]

    if cm.outcomes:
        lines += ["## Learning outcomes", ""]
        lines += [f"- **{lo}** {text}".rstrip() for lo, text in cm.outcomes.items()]
        lines.append("")

    for unit in sorted(cm.units):
        unit_title = cm.units[unit]
        lines += [f"## Unit {_unit_number(unit)}{' — ' + unit_title if unit_title else ''}", ""]
        if overview := cm.overviews.get(unit):
            lines += [overview, ""]
        topics = [t for t in cm.topics if t.unit == unit]
        if topics:
            lines += ["**Topics.**", ""]
            lines += [f"{n}. {t.title}" for n, t in enumerate(topics, 1)]
            lines.append("")
        if interactive := student_interactive(cm.interactives.get(unit, "")):
            lines += [f"**Activity.** {interactive}", ""]
    return "\n".join(lines).rstrip() + "\n"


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
        out = mdir / OUT_NAME
        out_rel = f"{m}/{OUT_NAME}"
        r.extra["path"] = out_rel
        if out.is_file() and not args.force:
            r.skipped = True
            r.diagnostics.append(Diagnostic("OVERVIEW_EXISTS", f"{out_rel} already exists, so it was left as it is.", file=out_rel,
                                            hint="Use --force to replace it with a fresh draft; the current version goes to .history/."))
            env.results.append(r)
            continue
        cm = load_course_map(mdir)
        text = render(m, module_title(src), cm)
        old = out.read_bytes() if out.is_file() else None
        if old is not None and old.decode("utf-8-sig", errors="replace") == text:
            r.skipped = True  # already exactly this draft: no new version to keep
            r.extra["units"] = len(cm.units)
            env.results.append(r)
            continue
        if old is not None:
            fsutil.save_with_history(out, old, keep=KEEP_VERSIONS)
        fsutil.write_text(out, text)
        r.extra["units"] = len(cm.units)
        r.artifacts.append(Envelope.artifact_for(target.root, out, "overview"))
        if not cm.units:
            r.diagnostics.append(Diagnostic("OVERVIEW_EMPTY", f"{rel} has no unit sections to summarise.", file=rel))
        env.results.append(r)
