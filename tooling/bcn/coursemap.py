"""Module-level documents: course-map.md, assets.md, activity.md, assignment-*.md.

The formats are documented in the README. They are deliberately plain markdown
(headings, bullet lists and pipe tables) so they read well in SharePoint.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .envelope import Diagnostic

LO_RE = re.compile(r"\bLO\d+\b")
LO_ITEM_RE = re.compile(r"^\s*[-*]\s+\*\*(LO\d+)\*\*[:.\s-]*(.*)$")
LO_ITEM_LOOSE_RE = re.compile(r"^\s*[-*]\s+\*\*([^*]+)\*\*")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
OUTSTANDING_DONE = {"delivered", "done", "received", "complete", "closed"}
# A unit's reading paragraph: "**Reading.** <free text>", alongside Overview/Recording/
# Interactive element paragraphs that already appear between a unit heading and its topic
# table. Free text, not a citation format bcn can validate — see _unit_paragraph().
READING_RE = re.compile(r"^\*\*Reading\.?\*\*\s*(.*)$", re.IGNORECASE)
# The unit's other labelled paragraphs, kept for bcn overview's student-facing summary.
OVERVIEW_RE = re.compile(r"^\*\*Overview\.?\*\*\s*(.*)$", re.IGNORECASE)
INTERACTIVE_RE = re.compile(r"^\*\*Interactive element\.?\*\*\s*(.*)$", re.IGNORECASE)
# Who is speaking, for compose's name tag: "**Speaker.** Dr Jane Smith, Associate Professor, ..."
# Above the first unit it covers the whole module; inside a unit it overrides that for the
# unit's topics. "**Speaker (zh).**" gives the Mandarin text. The first comma separates the
# name from the role line.
SPEAKER_RE = re.compile(r"^\*\*Speaker(?:\s*\((en|zh)\))?\.?\*\*\s*(.*)$", re.IGNORECASE)
# A citation boundary: end of sentence, followed by a capital letter — not by "(" or a
# lowercase letter, so "et al. (2021)" is never mistaken for two sentences.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


@dataclass
class MapTopic:
    unit: str
    code: str
    title: str
    minutes: int | None
    outcomes: list[str]
    line: int


@dataclass
class CourseMap:
    module: str
    path: Path
    outcomes: dict[str, str] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)
    topics: list[MapTopic] = field(default_factory=list)
    readings: dict[str, str] = field(default_factory=dict)  # unit -> its Reading paragraph, verbatim
    overviews: dict[str, str] = field(default_factory=dict)  # unit -> its Overview paragraph, verbatim
    interactives: dict[str, str] = field(default_factory=dict)  # unit -> its Interactive element paragraph, verbatim
    speakers: dict[str, dict[str, str]] = field(default_factory=dict)  # unit ("" = the module) -> lang -> Speaker text
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def topic_ids(self) -> list[str]:
        return [f"{self.module}-{t.unit}-{t.code}" for t in self.topics]

    def find(self, unit: str, code: str) -> MapTopic | None:
        for t in self.topics:
            if t.unit == unit and t.code == code:
                return t
        return None


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    out = []
    in_fence = False
    for i, line in enumerate(lines):
        if line.startswith("```"):
            in_fence = not in_fence
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if m:
            out.append((i + 1, len(m.group(1)), m.group(2)))
    return out


def _table_rows(lines: list[str], start: int) -> list[tuple[int, list[str]]]:
    """Rows of the first pipe table at or after start (0-based), header row excluded."""
    i = start
    while i < len(lines) and not lines[i].lstrip().startswith("|"):
        if lines[i].startswith("#"):
            return []
        i += 1
    if i + 1 >= len(lines):
        return []
    rows = []
    i += 2  # header + separator
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        rows.append((i + 1, [c.strip() for c in lines[i].strip().strip("|").split("|")]))
        i += 1
    return rows


# A section can also open with a bold label instead of a heading, as the Project templates
# write them: "**What you submit.** One PDF..." (the full stop or colon inside or outside the bold).
LABEL_RE = re.compile(r"^\s*\*\*(.+?)[.:]?\*\*[.:]?(\s|$)")


def _check_headings(lines: list[str], required: list[str], rel: str, diags: list[Diagnostic]) -> None:
    present = {h[2].strip().lower() for h in _headings(lines)}
    present |= {m.group(1).strip().lower() for line in lines if (m := LABEL_RE.match(line))}
    for entry in required:
        # "A|B": the section may be called either (the first is the one asked for).
        names = [n.strip() for n in entry.split("|") if n.strip()]
        if not names:
            continue
        if not any(p == n.lower() or p.endswith(" " + n.lower()) for n in names for p in present):
            want = names[0]
            also = f" (or '{names[1]}')" if len(names) == 2 else (f" (or one of: {', '.join(names[1:])})" if len(names) > 2 else "")
            diags.append(Diagnostic("DOC_HEADING_MISSING", f"{rel} has no '{want}' section{also}.", file=rel,
                                    hint=f"Add it as a bold label at the start of a paragraph ('**{want}.** ...') or as a heading ('## {want}')."))


def load_course_map(module_dir: Path, required_headings: list[str] | None = None, text: str | None = None) -> CourseMap:
    """text overrides the file's real content (e.g. an unsaved edit) without touching disk —
    the same in-memory-override idea rules.py's validate_topic() already uses for topic.md."""
    module = module_dir.name
    path = module_dir / "course-map.md"
    rel = f"{module}/course-map.md"
    cm = CourseMap(module, path)
    if text is None:
        if not path.is_file():
            cm.diagnostics.append(Diagnostic("DOC_MISSING", f"{rel} does not exist.", file=rel))
            return cm
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    else:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    if required_headings:
        _check_headings(lines, required_headings, rel, cm.diagnostics)

    # Two ways of writing a course map are accepted:
    #   units     "## U01 Title"             or  "## Unit 1 — Title"
    #   topics    a table under each unit whose first column is T01, U01-T01 or KV7016-U01-T01
    #   outcomes  "## Learning outcomes" with "- **LO1** text" items,
    #             or "## Outcome coverage" with a table whose first column is "LO1 text"
    section = None
    unit = None
    for i, line in enumerate(lines):
        m = HEADING_RE.match(line)
        if m and len(m.group(1)) == 2:
            text = m.group(2).strip()
            low = text.lower()
            if low.startswith("learning outcomes"):
                section, unit = "outcomes", None
                continue
            if low.startswith("outcome coverage") or low.startswith("outcomes"):
                section, unit = None, None
                for ln, cells in _table_rows(lines, i + 1):
                    om = re.match(r"^\**(LO\d+)\**[:.\s—-]*(.*)$", cells[0]) if cells else None
                    if om:
                        _add_outcome(cm, om.group(1), om.group(2).strip(), ln, rel)
                continue
            uid, title = _unit_heading(text)
            if uid:
                section, unit = "unit", uid
                if unit in cm.units:
                    cm.diagnostics.append(Diagnostic("DOC_DUPLICATE_ID", f"Unit {unit} is listed twice.", file=rel, line=i + 1))
                cm.units[unit] = title
                for store, rx in ((cm.readings, READING_RE), (cm.overviews, OVERVIEW_RE), (cm.interactives, INTERACTIVE_RE)):
                    if para := _unit_paragraph(lines, i + 1, rx):
                        store[unit] = para
                for ln, cells in _table_rows(lines, i + 1):
                    _map_row(cm, unit, cells, ln, rel)
                continue
            first = text.split()[0] if text.split() else ""
            if re.match(r"^u\d+$", first, re.IGNORECASE):
                cm.diagnostics.append(Diagnostic("DOC_ID_FORMAT", f"Unit id '{first}' must be U followed by two digits.",
                                                 file=rel, line=i + 1))
            section, unit = None, None
            continue
        if (sm := SPEAKER_RE.match(line.strip())) and sm.group(2).strip():
            cm.speakers.setdefault(unit if section == "unit" else "", {}).setdefault((sm.group(1) or "en").lower(), sm.group(2).strip())
        if section == "outcomes":
            om = LO_ITEM_RE.match(line)
            if om:
                _add_outcome(cm, om.group(1), om.group(2).strip(), i + 1, rel)
            elif (lm := LO_ITEM_LOOSE_RE.match(line)):
                cm.diagnostics.append(Diagnostic("DOC_ID_FORMAT", f"Outcome id '{lm.group(1)}' must be LO followed by a number.",
                                                 file=rel, line=i + 1))
    if not cm.units:
        cm.diagnostics.append(Diagnostic("DOC_HEADING_MISSING", f"{rel} has no unit sections, so no topics were found.", file=rel,
                                         hint="Give each unit a heading like '## Unit 1 — Title' (or '## U01 Title') followed by a topic table."))
    if not cm.outcomes:
        cm.diagnostics.append(Diagnostic("DOC_HEADING_MISSING", f"{rel} lists no learning outcomes.", file=rel,
                                         hint="Add an '## Outcome coverage' table (first column 'LO1 description') or a '## Learning outcomes' list."))
    for t in cm.topics:
        for lo in t.outcomes:
            if cm.outcomes and lo not in cm.outcomes:
                cm.diagnostics.append(Diagnostic("DOC_OUTCOME_UNKNOWN", f"{t.unit}-{t.code} cites {lo}, which is not a listed outcome.",
                                                 file=rel, line=t.line))
    return cm


def _unit_heading(text: str) -> tuple[str | None, str]:
    m = re.match(r"^(U\d{2})\b\s*[:—–-]?\s*(.*)$", text)
    if m:
        return m.group(1), m.group(2).strip()
    m = re.match(r"^Unit\s+(\d{1,2})\b\s*[:—–-]?\s*(.*)$", text, re.IGNORECASE)
    if m:
        return f"U{int(m.group(1)):02d}", m.group(2).strip()
    return None, ""


def _unit_paragraph(lines: list[str], start: int, rx: re.Pattern) -> str:
    """The unit's labelled paragraph ('**Reading.** ...' and so on), if it has one — scanned
    from just after the unit heading up to the next heading (so it never bleeds into the
    following unit)."""
    for line in lines[start:]:
        if HEADING_RE.match(line):
            break
        m = rx.match(line.strip())
        if m:
            return m.group(1).strip()
    return ""


def speaker_for(cm: CourseMap, unit: str, lang: str) -> tuple[str, str] | None:
    """(name, role) for a topic's name tag, or None if the course map names no speaker.

    The unit's own Speaker line wins over the module's, so a guest in one unit is shown even
    where only the module's main presenter has a Mandarin line. Within each, the language's
    own text comes first, then the English.
    """
    for key in (unit, ""):
        texts = cm.speakers.get(key, {})
        text = texts.get(lang) or texts.get("en")
        if text:
            name, role = (re.split(r"[,，]", text, maxsplit=1) + [""])[:2]
            return name.strip(), role.strip()
    return None


def split_citations(reading: str) -> list[str]:
    """A Reading paragraph, split into one entry per sentence. The text is free prose, not
    a citation format bcn can parse or validate — this is a readability split, not an
    attempt to tell a real second citation from a note like "revisited" or "still to be
    identified": those come through as their own entries too, which a human reading the
    aggregated list can tell apart more easily than bcn ever could from the text alone."""
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(reading.strip()) if s.strip()]


def _add_outcome(cm: CourseMap, lo: str, text: str, ln: int, rel: str) -> None:
    if lo in cm.outcomes:
        cm.diagnostics.append(Diagnostic("DOC_DUPLICATE_ID", f"Outcome {lo} is listed twice.", file=rel, line=ln))
    cm.outcomes[lo] = text


def _map_row(cm: CourseMap, unit: str, cells: list[str], ln: int, rel: str) -> None:
    if not cells or not cells[0]:
        return
    raw = cells[0].strip("* `")
    m = re.match(rf"^(?:{re.escape(cm.module)}-)?(?:(U\d{{2}})-)?(T\d{{2}})$", raw)
    if not m:
        cm.diagnostics.append(Diagnostic("DOC_ID_FORMAT", f"Topic id '{raw}' should look like T01 or {unit}-T01.", file=rel, line=ln))
        return
    if m.group(1) and m.group(1) != unit:
        cm.diagnostics.append(Diagnostic("DOC_ID_FORMAT", f"Topic {raw} is listed under {unit}.", file=rel, line=ln))
        return
    code = m.group(2)
    if cm.find(unit, code):
        cm.diagnostics.append(Diagnostic("DOC_DUPLICATE_ID", f"{unit}-{code} is listed twice.", file=rel, line=ln))
        return
    title = cells[1] if len(cells) > 1 else ""
    minutes = None
    if len(cells) > 2 and cells[2]:
        try:
            minutes = int(cells[2])
        except ValueError:
            cm.diagnostics.append(Diagnostic("DOC_ID_FORMAT", f"Minutes '{cells[2]}' for {unit}-{code} is not a whole number.",
                                             file=rel, line=ln))
    outcomes = LO_RE.findall(cells[3]) if len(cells) > 3 else []
    cm.topics.append(MapTopic(unit, code, title, minutes, outcomes, ln))


def module_title(p: Path) -> str | None:
    """A document's own subtitle: the text of its first "# " heading, with the parent
    directory's name (the module code for course-map.md/assignment-N.md, the unit id for
    activity.md) stripped off the front if it's there. None if the file can't be read, has
    no such heading, or the heading is just a generic label ("KV7016 — Course map" names the
    document, not the module, so that one's not a subtitle worth showing)."""
    try:
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                title = title[len(p.parent.name):].strip(" :-—–") if title.startswith(p.parent.name) else title
                return None if title.lower() in ("course map", "course-map", "") else title
    except OSError:
        return None
    return None


@dataclass
class AssetRequest:
    asset: str
    topics: list[str]
    status: str
    line: int

    @property
    def outstanding(self) -> bool:
        return self.status.strip().lower() not in OUTSTANDING_DONE


def load_assets(module_dir: Path) -> list[AssetRequest]:
    path = module_dir / "assets.md"
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    out: list[AssetRequest] = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1]):
            header = [c.strip().lower() for c in line.strip().strip("|").split("|")]
            try:
                ia, it, is_ = header.index("asset"), header.index("topic"), header.index("status")
            except ValueError:
                continue
            for ln, cells in _table_rows(lines, i):
                if len(cells) <= max(ia, it, is_):
                    continue
                topics = re.findall(r"[A-Z]{2}\d{4}-U\d{2}-T\d{2}", cells[it])
                out.append(AssetRequest(cells[ia].strip("` "), topics, cells[is_], ln))
    return out


def validate_doc(path: Path, rel: str, required: list[str], outcomes: dict[str, str], unit: str | None = None,
                 text: str | None = None, lang: str = "en", required_zh: list[str] | None = None) -> list[Diagnostic]:
    """lang picks which required-headings list applies: required for "en", required_zh (which
    defaults to empty, i.e. skipped) for "zh" — there's no established convention yet for
    translated heading text, so a programme that wants it checked configures required_zh itself."""
    diags: list[Diagnostic] = []
    lines = (text.replace("\r\n", "\n").replace("\r", "\n").splitlines() if text is not None
             else path.read_text(encoding="utf-8-sig").splitlines())
    _check_headings(lines, (required_zh or []) if lang == "zh" else required, rel, diags)
    for i, line in enumerate(lines):
        for lo in LO_RE.findall(line):
            if outcomes and lo not in outcomes:
                diags.append(Diagnostic("DOC_OUTCOME_UNKNOWN", f"{rel} cites {lo}, which is not in the course map.", file=rel, line=i + 1))
        for bad in re.findall(r"\b[Uu]\d{1}\b|\bu\d{2}\b", line):
            diags.append(Diagnostic("DOC_ID_FORMAT", f"'{bad}' is not a well-formed unit id (U followed by two digits).",
                                    file=rel, line=i + 1))
    return diags


# A template's fill-in-the-blank: [like this], but not a markdown link [text](url) or footnote [^1].
PLACEHOLDER_RE = re.compile(r"\[(?!\^)[^\]\n]+\](?!\()")
AI_OPTIONS = {"none": "no ai use permitted", "any": "any ai use permitted", "conditions": "under the following conditions"}


def _section(lines: list[str], label: str) -> tuple[int, list[str]] | None:
    """The line a bold label or heading named label starts on, and its lines up to the next one."""
    start = None
    for i, line in enumerate(lines):
        m = LABEL_RE.match(line) or HEADING_RE.match(line)
        name = (m.group(1) if LABEL_RE.match(line) else m.group(2)) if m else None
        if start is None:
            if name and name.strip().rstrip(".:").lower() == label.lower():
                start = i
        elif name:
            return start, lines[start:i]
    return (start, lines[start:]) if start is not None else None


PERMITTED_VALUES = ("Yes", "No")


def _permitted_values(body: list[str], start: int, rel: str) -> list[Diagnostic]:
    """Each use in the table of permitted AI uses answered Yes or No: a symbol (✓, ✘) is
    ambiguous to a student and may not exist in the theme's font. Header and separator rows,
    and a sub-heading row (its first cell in *italics*, the second empty), are skipped."""
    out: list[Diagnostic] = []
    for k, line in enumerate(body):
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        prev = body[k - 1].strip() if k else ""
        nxt = body[k + 1].strip() if k + 1 < len(body) else ""
        if re.fullmatch(r"[\s|:-]+", s) or (re.fullmatch(r"[\s|:-]+", nxt) and not prev.startswith("|")):
            continue  # separator, or the header above it
        if len(cells) < 2 or re.fullmatch(r"([*_]).+\1", cells[0]) and not cells[-1]:
            continue
        if cells[-1] not in PERMITTED_VALUES:
            out.append(Diagnostic("DOC_AI_USE_VALUE", f"{rel}: '{cells[0]}' is marked '{cells[-1]}' in the table of permitted AI uses; "
                                  "use Yes or No.", file=rel, line=start + k + 1,
                                  hint="Answer every use Yes or No, so students can't misread it."))
    return out


def validate_assignment(lines: list[str], rel: str, lang: str) -> list[Diagnostic]:
    """An assignment brief's own checks, beyond its headings: no template placeholder left
    unfilled, and (English only: a translation words the options its own way) an Acceptable
    AI use section that picks exactly one option, with its table of uses only under
    "AI use permitted under the following conditions", each use answered Yes or No."""
    diags: list[Diagnostic] = []
    for i, line in enumerate(lines):
        for ph in PLACEHOLDER_RE.findall(line):
            diags.append(Diagnostic("DOC_PLACEHOLDER", f"{rel} still has the template placeholder {ph}.", file=rel, line=i + 1,
                                    hint="Replace it with this assignment's own text, or delete it."))
    if lang == "zh":
        return diags
    sec = _section(lines, "Acceptable AI use")
    if sec is None:
        return diags  # DOC_HEADING_MISSING already says so, if the programme requires it
    start, body = sec
    text = " ".join(body).lower()
    chosen = [k for k, phrase in AI_OPTIONS.items() if phrase in text]
    if len(chosen) != 1:
        diags.append(Diagnostic("DOC_AI_USE_OPTION", f"{rel}'s Acceptable AI use section should give exactly one of: No AI use permitted, "
                                f"Any AI use permitted, or AI use permitted under the following conditions"
                                f"{' (it has none)' if not chosen else ' (it has ' + str(len(chosen)) + ')'}.", file=rel, line=start + 1))
    else:
        has_table = any(line.strip().startswith("|") for line in body)
        if chosen[0] == "conditions" and not has_table:
            diags.append(Diagnostic("DOC_AI_USE_OPTION", f"{rel} permits AI use under conditions but has no table of the permitted uses.",
                                    file=rel, line=start + 1))
        elif chosen[0] == "conditions":
            diags += _permitted_values(body, start, rel)
        elif chosen[0] != "conditions" and has_table:
            diags.append(Diagnostic("DOC_AI_USE_OPTION", f"{rel} has a table of permitted AI uses, which only applies under conditions; delete it.",
                                    file=rel, line=start + 1, level="warn"))
    return diags


def validate_activity(path: Path, rel: str, required: list[str], outcomes: dict[str, str], module: str, unit: str,
                      types: list[str], text: str | None = None, lang: str = "en",
                      required_zh: list[str] | None = None, en_path: Path | None = None) -> list[Diagnostic]:
    """An activity: optional front matter (unit, type, lang), required headings if configured, outcome refs.
    text overrides the file's real content; a quiz-type activity's question content is still
    read from disk even then (bcn qti's parser has no text-override hook), so a dry-run of an
    edited quiz won't reflect unsaved question changes until it is actually saved.

    lang="zh" (path is .../activity.zh.md): the quiz parity check also compares against the
    English sibling activity.md, so a translation can't silently change which option is
    correct or drop a question (text/feedback are expected to differ — that's the point).
    en_path names that English when path is not beside it (a returned file checked in place)."""
    diags = validate_doc(path, rel, required, outcomes, unit, text=text, lang=lang, required_zh=required_zh)
    lines = (text.replace("\r\n", "\n").replace("\r", "\n").splitlines() if text is not None
             else path.read_text(encoding="utf-8-sig").splitlines())
    if lines and lines[0].strip() == "---":
        fm: dict[str, tuple[str, int]] = {}
        for i in range(1, min(len(lines), 30)):
            if lines[i].strip() == "---":
                break
            if ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                fm[k.strip()] = (v.strip().strip("'\""), i + 1)
        want = f"{module}-{unit}"
        if "unit" in fm and fm["unit"][0] not in (want, unit):
            diags.append(Diagnostic("DOC_ID_FORMAT", f"{rel} says unit: {fm['unit'][0]}, but it is the activity for {want}.",
                                    file=rel, line=fm["unit"][1]))
        if types and "type" in fm and fm["type"][0] not in types:
            diags.append(Diagnostic("DOC_ID_FORMAT", f"{rel} has type: {fm['type'][0]}; expected one of {', '.join(types)}.",
                                    file=rel, line=fm["type"][1]))
        if fm.get("type", ("",))[0] == "quiz":
            from .quiz import parity_diagnostics, parse_quiz  # the same parser bcn qti exports with
            zh_quiz = parse_quiz(path, rel)
            diags.extend(zh_quiz.diagnostics)
            if lang == "zh":
                en_path = en_path or path.with_name(path.name[:-len(".zh.md")] + ".md")
                if en_path.is_file():
                    diags.extend(parity_diagnostics(parse_quiz(en_path, rel.replace(".zh.md", ".md")), zh_quiz, rel))
    return diags
