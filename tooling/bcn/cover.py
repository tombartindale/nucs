"""The cover of an assignment brief's PDF: the university's assessment-brief table, and the
module learning outcomes the brief addresses.

University policy puts each run's dates, tutor and so on into the printed brief. They are set
in the English brief's front matter, one "key: value" line each (FIELDS below), and filled in
by staff once the run's dates are known: the module leader's Claude Project leaves them empty.
A Mandarin brief's PDF takes them from the English brief, so they are never copied across.

Module title, code and assessment title are not in the front matter: they come from the course
map, the module id and the brief's own first heading.
"""

from __future__ import annotations

import re
from pathlib import Path

from .envelope import Diagnostic

# The university form's rows, in its order, and the front-matter key each is set by.
# None: filled in by bcn.
FIELDS: list[tuple[str, str | None]] = [
    ("Module Title", None),
    ("Module Code", None),
    ("Academic Year / Semester", "year"),
    ("Module Tutor / Email (all queries)", "tutor"),
    ("% Weighting (to overall module)", "weighting"),
    ("Assessment Title", None),
    ("Date of Handout to Students", "handout_date"),
    ("Mechanism for Handout", "handout_mechanism"),
    ("Deadline for Attempt Submission by Students", "deadline"),
    ("Mechanism for Submission", "submission_mechanism"),
    ("Submission Format / Word Count", "format"),
    ("Date by which Work, Feedback and Marks will be returned", "return_date"),
    ("Mechanism for return of Feedback and Marks", "return_mechanism"),
]
KEYS = [k for _, k in FIELDS if k]
OTHER_KEYS = {"module", "assignment", "lang"}
NOT_SET = "*Not set*"


def front_matter(lines: list[str]) -> dict[str, tuple[str, int]]:
    """key -> (value, 1-based line), from a leading --- block."""
    out: dict[str, tuple[str, int]] = {}
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                break
            if ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                out[k.strip()] = (v, i + 1)
    return out


def values_for(english: Path) -> dict[str, str]:
    """The cover's values, by key, from the English brief."""
    if not english.is_file():
        return {}
    fm = front_matter(english.read_text(encoding="utf-8-sig").splitlines())
    return {k: fm[k][0] for k in KEYS if k in fm and fm[k][0]}


def missing(values: dict[str, str]) -> list[str]:
    return [k for k in KEYS if not values.get(k)]


def validate(lines: list[str], rel: str) -> list[Diagnostic]:
    """An English brief's cover fields. Warnings only: a brief can be drafted, checked and
    translated before its dates are known; bcn docpdf prints "Not set" in an empty cell."""
    fm = front_matter(lines)
    diags = [Diagnostic("DOC_DETAILS_LABEL", f"{rel}'s front matter has '{k}', which is not on the assessment brief's cover.",
                        level="warn", file=rel, line=line, hint="Use: " + ", ".join(KEYS) + ".")
             for k, (_, line) in fm.items() if k not in KEYS and k not in OTHER_KEYS]
    gaps = missing({k: v for k, (v, _) in fm.items()})
    if gaps:
        diags.append(Diagnostic("DOC_DETAILS_MISSING", f"{rel}'s cover has no {', '.join(gaps)} yet.", level="warn", file=rel, line=1,
                                hint="Fill them in in the front matter (between the --- lines) once this run's dates are known."))
    return diags


def _addressed(lines: list[str]) -> list[str]:
    """The LOn ids in the brief's "Outcomes addressed" section, in order."""
    out: list[str] = []
    on = False
    for line in lines:
        s = line.strip()
        label = re.match(r"^\*\*(.+?)[.:]?\*\*|^#{1,6}\s+(.*)$", s)
        if label:
            name = (label.group(1) or label.group(2) or "").strip().rstrip(".:").lower()
            on = name == "outcomes addressed"
        if on:
            out += [lo for lo in re.findall(r"\bLO\d+\b", s) if lo not in out]
    return out


def cover_lines(values: dict[str, str], module: str, module_title: str | None, title: str | None,
                brief: list[str], outcomes: dict[str, str]) -> list[str]:
    """The cover as markdown, to go straight after the brief's own heading."""
    auto = {"Module Title": module_title or "", "Module Code": module, "Assessment Title": title or ""}
    rows = ["| Assessment brief | |", "| --- | --- |"]
    for label, key in FIELDS:
        v = auto[label] if key is None else values.get(key, "")
        rows.append(f"| **{label}:** | {(v or NOT_SET).replace('|', '/')} |")
    out = rows + [""]
    los = _addressed(brief)
    if los:
        out += ["## Module learning outcomes", ""]
        out += [f"- **{lo}** {outcomes.get(lo, '')}".rstrip() for lo in los]
        out += ["", f"**This assessment addresses learning outcomes** {', '.join(los)}.", ""]
    return out
