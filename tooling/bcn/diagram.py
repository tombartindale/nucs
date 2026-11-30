"""The words in a slide diagram: an SVG whose text is live <text>/<tspan> elements, as Claude
draws them (authoring/instructions.md). Translation sends only the words (one numbered line
each, bcn translation's <topic_id>.diagrams.md) and builds the Mandarin diagram from the
English one with those words swapped in, so a translator never edits a picture.

The SVG is never re-serialised: each run of text is found by its byte offsets (expat reports
where every event starts) and only those bytes are replaced, so layout, styling, ids,
comments and whatever an editor put in stay exactly as they were.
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
