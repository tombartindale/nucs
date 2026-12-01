"""The words in a slide diagram: an SVG whose text is live <text>/<tspan> elements, as Claude
draws them (authoring/instructions.md). Translation sends only the words (bcn translation's
<topic_id>.diagrams.md) and builds the Mandarin diagram from the English one with those words
swapped in, so a translator never edits a picture.

Each <text> element is one phrase, numbered by its place among the SVG's <text> elements. A
label drawn on several lines (one <tspan> per line) travels as one phrase with " | " where
each line breaks, so a translator can reorder its words; the translation's own breaks decide
the Mandarin lines. Text made only of figures ("35", "+3", "4.5", "10%") is not sent: it stays
as it is, and its number is simply skipped, so no other phrase moves.

The SVG is never re-serialised: each run of text is found by its byte offsets (expat reports
where every event starts) and only those bytes are replaced, so layout, styling, ids,
comments and whatever an editor put in stay exactly as they were.

runs/strings/apply_strings are the first format (one numbered line per run of text, numbered
in order), kept to import a diagrams.md that went out in it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from xml.parsers import expat

TEXT_TAGS = {"text", "tspan", "textPath"}
_UNSAFE = re.compile(rb"<!(DOCTYPE|ENTITY)", re.I)
_LEAD = re.compile(rb"^\s*")
_TRAIL = re.compile(rb"\s*$")


class DiagramError(ValueError):
    """An SVG bcn will not take text out of (bad XML, a DOCTYPE, CDATA inside text)."""


@dataclass(frozen=True)
class Run:
    start: int  # byte offsets of the run's raw text in the file (entities and all)
    end: int
    text: str   # decoded, whitespace-trimmed


def _local(name: str) -> str:
    return name.rsplit(" ", 1)[-1].rsplit(":", 1)[-1]


def runs(svg: bytes) -> list[Run]:
    """Each run of words in a text element, in document order: the text between two tags whose
    innermost element is <text>, <tspan> or <textPath>. Whitespace-only runs (the line breaks
    between <tspan>s) are not words and are left out."""
    if _UNSAFE.search(svg):
        raise DiagramError("The SVG has a DOCTYPE or entity declarations; bcn does not read those.")
    p = expat.ParserCreate(namespace_separator=" ")
    stack: list[str] = []
    out: list[Run] = []
    pending: dict = {}  # the run being read: start offset and the text so far

    def close(at: int) -> None:
        if pending:
            text = "".join(pending["parts"]).strip()
            if text:
                out.append(Run(pending["start"], at, text))
            pending.clear()

    def start(name, _attrs):
        close(p.CurrentByteIndex)
        stack.append(_local(name))

    def end(_name):
        close(p.CurrentByteIndex)
        stack.pop()

    def chars(data):
        if not stack or stack[-1] not in TEXT_TAGS:
            return
        if not pending:
            pending.update(start=p.CurrentByteIndex, parts=[])
        pending["parts"].append(data)

    def cdata():
        if stack and stack[-1] in TEXT_TAGS:
            raise DiagramError("The SVG has CDATA inside its text; bcn does not read that.")

    def other(*_a):
        close(p.CurrentByteIndex)

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    p.StartCdataSectionHandler = cdata
    p.CommentHandler = p.ProcessingInstructionHandler = other
    try:
        p.Parse(svg, True)
    except expat.ExpatError as e:
        raise DiagramError(f"The SVG is not well-formed XML: {e}.") from e
    return out


def strings(svg: bytes) -> list[str]:
    """The words of a diagram, one entry per run, in document order."""
    return [r.text for r in runs(svg)]


def has_text(svg: bytes) -> bool:
    """False for an SVG with no live text (its words turned into outlines), or one bcn can't read:
    those go to the translator as an image to edit instead."""
    try:
        return bool(runs(svg))
    except DiagramError:
        return False


def _escape(s: str) -> bytes:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").encode("utf-8")


def apply_strings(svg: bytes, new: list[str]) -> bytes:
    """The same SVG with each run's words replaced by the matching entry of `new`, keeping the
    whitespace around each run as it was. Raises DiagramError when the counts differ."""
    rs = runs(svg)
    if len(rs) != len(new):
        raise DiagramError(f"The diagram has {len(rs)} pieces of text; {len(new)} translations were given.")
    out, at = bytearray(), 0
    for r, s in zip(rs, new):
        raw = svg[r.start:r.end]
        lead, trail = _LEAD.match(raw).group(0), _TRAIL.search(raw).group(0)  # type: ignore[union-attr]
        out += svg[at:r.start] + lead + _escape(s.strip()) + trail
        at = r.end
    return bytes(out + svg[at:])


# -- phrases: one per <text> element -------------------------------------------------------------

LINE_BREAK = " | "  # where a multi-line label breaks, in diagrams.md
_BREAK = re.compile(r"\s*\|\s*")
# Figures alone: a chart's ticks and values. U+2212 is the typographic minus sign.
_FIGURES = re.compile(r"[\d\s+\-.,%−]+")
_NUM = re.compile(r"^\s*(-?\d*\.?\d+)\s*(px)?\s*$")
_ZERO = re.compile(r"^\s*[-+]?0*\.?0*\s*([a-z%]*)\s*$", re.I)
_POS_ATTR = re.compile(rb"""\s(?:id|y|dy)\s*=\s*(?:"[^"]*"|'[^']*')""")
_TAG_NAME = re.compile(rb"<([^\s/>]+)")
DEFAULT_LEADING = "1.2em"


@dataclass(frozen=True)
class Phrase:
    number: int        # its <text> element's place among the SVG's <text> elements, from 1
    text: str          # its words, whitespace collapsed, LINE_BREAK between lines
    translatable: bool  # False for figures alone, which are not sent


@dataclass
class _El:
    attrs: dict
    start: int       # the '<' of its start tag
    inner: int       # just past its start tag
    close: int = -1  # the '<' of its end tag (inner, for an empty element)
    end: int = -1    # just past its end tag
    children: int = 0


@dataclass
class _Line:
    tspans: list   # [_El]: the <tspan> that starts the line and any that continue it
    chars: list


@dataclass
class _Text:
    number: int
    el: _El
    lines: list = None      # [_Line]
    direct: list = None     # text directly inside <text> (outside any <tspan>)
    runs: list = None       # [Run] inside it, for the single-line case
    path: bool = False      # it holds a <textPath>

    def __post_init__(self):
        self.lines, self.direct, self.runs = [], [], []

    def line_texts(self) -> list[str]:
        return [t for t in (_collapse("".join(line.chars)) for line in self.lines) if t]

    def multiline(self) -> bool:
        """Laid out as lines of <tspan>s, with no words of its own between them."""
        return bool(self.lines) and not _collapse("".join(self.direct)) and not self.path


def _collapse(s: str) -> str:
    return " ".join(s.split())


def _tag_end(svg: bytes, i: int) -> int:
    """The offset just past the start tag beginning at i."""
    quote = None
    while i < len(svg):
        c = svg[i:i + 1]
        if quote:
            if c == quote:
                quote = None
        elif c in (b'"', b"'"):
            quote = c
        elif c == b">":
            return i + 1
        i += 1
    raise DiagramError("A tag in the SVG never closes.")


def _starts_line(attrs: dict) -> bool:
    """A <tspan> with its own y, or a dy that moves it down or up, starts a new line; one
    without (a bold word, say) continues the line before it."""
    if "y" in attrs:
        return True
    dy = attrs.get("dy")
    return dy is not None and not _ZERO.match(dy.split()[0] if dy.split() else "0")


def _texts(svg: bytes) -> list[_Text]:
    """Every <text> element, in document order, with its lines and runs."""
    if _UNSAFE.search(svg):
        raise DiagramError("The SVG has a DOCTYPE or entity declarations; bcn does not read those.")
    p = expat.ParserCreate(namespace_separator=" ")
    stack: list[tuple[str, _El | None]] = []
    out: list[_Text] = []
    count = 0
    cur: list[_Text] = []       # the <text> being read
    line_of: dict[int, _Line] = {}  # id(tspan _El) -> the line it belongs to
    in_line: list[_Line] = []   # the line whose tspan we are inside, if any
    pending: dict = {}

    def close(at: int) -> None:
        if pending:
            text = "".join(pending["parts"]).strip()
            if text and cur:
                cur[0].runs.append(Run(pending["start"], at, text))
            pending.clear()

    def start(name, attrs):
        nonlocal count
        at = p.CurrentByteIndex
        close(at)
        local = _local(name)
        el = None
        if local == "text" and not cur:
            count += 1
            el = _El(attrs, at, _tag_end(svg, at))
            cur.append(_Text(count, el))
        elif cur:
            if stack and stack[-1][1] is not None:
                stack[-1][1].children += 1
            el = _El(attrs, at, _tag_end(svg, at))
            if local == "textPath":
                cur[0].path = True
            if local == "tspan" and stack and stack[-1][1] is cur[0].el:
                t = cur[0]
                if not t.lines or _starts_line(attrs):
                    t.lines.append(_Line([], []))
                t.lines[-1].tspans.append(el)
                line_of[id(el)] = t.lines[-1]
                in_line.append(t.lines[-1])
        if el is not None and svg[el.inner - 2:el.inner] == b"/>":
            el.close = el.end = el.inner
        stack.append((local, el))

    def end(_name):
        at = p.CurrentByteIndex
        close(at)
        local, el = stack.pop()
        if el is not None and el.end < 0:
            el.close, el.end = at, _tag_end(svg, at)
        if el is not None and id(el) in line_of:
            in_line.pop()
        if cur and el is cur[0].el:
            out.append(cur.pop())

    def chars(data):
        if not stack or stack[-1][0] not in TEXT_TAGS or not cur:
            return
        if not pending:
            pending.update(start=p.CurrentByteIndex, parts=[])
        pending["parts"].append(data)
        if in_line:
            in_line[-1].chars.append(data)
        else:
            cur[0].direct.append(data)  # in the <text> itself, or e.g. a <textPath>

    def cdata():
        if stack and stack[-1][0] in TEXT_TAGS:
            raise DiagramError("The SVG has CDATA inside its text; bcn does not read that.")

    def other(*_a):
        close(p.CurrentByteIndex)

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    p.StartCdataSectionHandler = cdata
    p.CommentHandler = p.ProcessingInstructionHandler = other
    try:
        p.Parse(svg, True)
    except expat.ExpatError as e:
        raise DiagramError(f"The SVG is not well-formed XML: {e}.") from e
    return out


def _phrase(t: _Text) -> Phrase | None:
    if t.multiline():
        lines = t.line_texts()
    else:
        whole = _collapse(" ".join(r.text for r in t.runs)) if t.runs else ""
        lines = [whole] if whole else []
    if not lines:
        return None
    return Phrase(t.number, LINE_BREAK.join(lines), not _FIGURES.fullmatch(" ".join(lines)))


def phrases(svg: bytes) -> list[Phrase]:
    """Each <text> element with words in it, in document order, figures-only ones included."""
    return [ph for t in _texts(svg) if (ph := _phrase(t))]


def with_pipes(svg: bytes) -> list[int]:
    """The numbers of the <text>s whose own words hold a |, which a translation would split."""
    return [t.number for t in _texts(svg) if any("|" in s for s in t.line_texts() + ["".join(t.direct)])]


def to_translate(svg: bytes) -> list[Phrase]:
    """The phrases a translator gets: all but those made only of figures."""
    return [ph for ph in phrases(svg) if ph.translatable]


def _num(v: str | None) -> float | None:
    m = _NUM.match(v or "")
    return float(m.group(1)) if m else None


def _fmt(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _first(v: str | None) -> str | None:
    return v.replace(",", " ").split()[0] if v and v.replace(",", " ").split() else None


def _set_inner(svg: bytes, el: _El, s: str) -> tuple[int, int, bytes]:
    """An edit putting s inside el: the whitespace around plain text is kept as it was."""
    if el.children == 0 and el.close > el.inner:
        raw = svg[el.inner:el.close]
        lead, trail = _LEAD.match(raw).group(0), _TRAIL.search(raw).group(0)  # type: ignore[union-attr]
        return el.inner, el.close, lead + _escape(s) + trail
    return el.inner, el.close, _escape(s)


def _with_attrs(tag: bytes, attrs: list[tuple[str, str]]) -> bytes:
    """A start tag with its id, y and dy taken out and attrs put in."""
    tag = _POS_ATTR.sub(b"", tag)
    body = tag[:-1].rstrip()
    extra = b"".join(f' {k}="{v}"'.encode() for k, v in attrs)
    return body + extra + b">"


def _more_lines(svg: bytes, t: _Text, lines: list[_Line], parts: list[str]) -> bytes:
    """New <tspan>s after the last line for each of parts, at the label's line spacing."""
    last, prev = lines[-1].tspans[0], (lines[-2].tspans[0] if len(lines) > 1 else None)
    tag = svg[last.start:last.inner]
    name = _TAG_NAME.match(tag).group(1)  # type: ignore[union-attr]
    x = last.attrs.get("x") or lines[0].tspans[0].attrs.get("x") or _first(t.el.attrs.get("x")) or "0"
    ly, py = _num(last.attrs.get("y")), (_num(prev.attrs.get("y")) if prev else None)
    sep = b""
    if prev is not None:
        between = svg[lines[-2].tspans[-1].end:last.start]
        sep = between if not between.strip() else b""
    out = b""
    for j, s in enumerate(parts, 1):
        if ly is not None and py is not None:
            pos = [("y", _fmt(ly + (ly - py) * j))]
        elif prev is not None and last.attrs.get("dy") and _starts_line({"dy": last.attrs["dy"]}):
            pos = [("dy", last.attrs["dy"])]
        else:
            pos = [("dy", DEFAULT_LEADING)]
        attrs = ([] if "x" in last.attrs else [("x", x)]) + pos
        out += sep + _with_attrs(tag, attrs) + _escape(s) + b"</" + name + b">"
    return out


def _edits(svg: bytes, t: _Text, translation: str) -> list[tuple[int, int, bytes]]:
    parts = [s for s in _BREAK.split(translation.strip()) if s]
    if not parts:
        return []
    if t.path:
        parts = [" ".join(parts)]
    if t.multiline():
        lines = [line for line in t.lines if _collapse("".join(line.chars))]
        k, m = len(lines), len(parts)
        edits = []
        for i in range(min(k, m)):
            g = lines[i].tspans
            edits.append(_set_inner(svg, g[0], parts[i]))
            if len(g) > 1:
                edits.append((g[0].end, g[-1].end, b""))  # words that continued the line
        if m < k:
            edits.append((lines[m - 1].tspans[-1].end, lines[k - 1].tspans[-1].end, b""))
        elif m > k:
            at = lines[-1].tspans[-1].end
            edits.append((at, at, _more_lines(svg, t, lines, parts[k:])))
        return edits
    if len(parts) == 1:
        if not t.runs:
            return []
        first = t.runs[0]
        raw = svg[first.start:first.end]
        lead, trail = _LEAD.match(raw).group(0), _TRAIL.search(raw).group(0)  # type: ignore[union-attr]
        return [(first.start, first.end, lead + _escape(parts[0]) + trail)] + [(r.start, r.end, b"") for r in t.runs[1:]]
    # One line in the English, several in the translation: the <text>'s words become lines.
    x = _first(t.el.attrs.get("x")) or "0"
    body = f'<tspan x="{x}">'.encode() + _escape(parts[0]) + b"</tspan>"
    body += b"".join(f'<tspan x="{x}" dy="{DEFAULT_LEADING}">'.encode() + _escape(s) + b"</tspan>" for s in parts[1:])
    return [(t.el.inner, t.el.close, body)]


def apply_phrases(svg: bytes, new: dict[int, str]) -> bytes:
    """The same SVG with each <text> numbered in `new` holding its translation, split into lines
    at each |. Every other <text> stays as it was. Raises DiagramError for a number that is
    not one of the SVG's phrases."""
    texts = {t.number: t for t in _texts(svg)}
    known = {ph.number: ph.text for ph in (_phrase(t) for t in texts.values()) if ph}
    unknown = sorted(set(new) - set(known))
    if unknown:
        raise DiagramError(f"The diagram has no text numbered {', '.join(map(str, unknown))}.")
    # A phrase given back as it was is left exactly as it was, inline styling and all.
    edits = sorted((e for n, s in new.items() if _collapse(s) != known[n] for e in _edits(svg, texts[n], s)),
                   key=lambda e: (e[0], e[1]))
    out, at = bytearray(), 0
    for start, end, data in edits:
        out += svg[at:start] + data
        at = end
    return bytes(out + svg[at:])


def _root_tag_end(svg: bytes) -> int:
    """The offset just past the root element's start tag."""
    p = expat.ParserCreate()
    found: list[int] = []

    def start(_name, _attrs):
        if not found:
            found.append(p.CurrentByteIndex)
    p.StartElementHandler = start
    try:
        p.Parse(svg, True)
    except expat.ExpatError as e:
        raise DiagramError(f"The SVG is not well-formed XML: {e}.") from e
    if not found:
        raise DiagramError("The SVG has no root element.")
    i, quote = found[0], None
    while i < len(svg):
        c = svg[i:i + 1]
        if quote:
            if c == quote:
                quote = None
        elif c in (b'"', b"'"):
            quote = c
        elif c == b">":
            if svg[i - 1:i] == b"/":
                raise DiagramError("The SVG's root element is empty.")
            return i + 1
        i += 1
    raise DiagramError("The SVG's root element never closes its start tag.")


def with_style(svg: bytes, css: str) -> bytes:
    """The SVG with a <style> block first inside its root element: how render gives a diagram the
    theme's fonts. An SVG drawn as an image cannot see the page's fonts, but it can use an
    @font-face whose font is embedded in the SVG itself as a data: URL."""
    if _UNSAFE.search(svg):
        raise DiagramError("The SVG has a DOCTYPE or entity declarations; bcn does not read those.")
    at = _root_tag_end(svg)
    block = f'<style type="text/css"><![CDATA[{css.replace("]]>", "")}]]></style>'.encode("utf-8")
    return svg[:at] + block + svg[at:]
