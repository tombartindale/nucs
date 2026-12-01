"""bcn diagram: a slide's diagram as SVG with live text, so it can be translated by its words.

A draft figure often arrives as a PNG with its English baked into the pixels, which a
translator can only redraw. Redrawn as SVG with every label a real <text> element (as
authoring/instructions.md asks of diagrams), it is translated like any other diagram: bcn
translation sends its words in <topic_id>.diagrams.md and builds assets/<name>.zh.svg from the
returned ones.

    bcn diagram <topic>                                list the topic's slide images: each SVG
                                                       diagram with the words the translator
                                                       gets, and the images that are not one
    bcn diagram <topic> --image assets/x.png --from FILE [--replace]
                                                       save FILE as assets/x.svg and point every
                                                       slide showing assets/x.png at it, in
                                                       topic.md and topic.zh.md; once done,
                                                       --image assets/x.svg (or x.png again)
                                                       revises that diagram in place

The PNG stays in assets/ (nothing refers to it any more); the replaced topic.md and
topic.zh.md are kept in .history/, as bcn edit keeps them. A different assets/x.svg already
there (including one being revised) is not overwritten without --replace.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path, PurePosixPath
from xml.parsers import expat

from .. import diagram, fsutil
from ..config import load
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..rules import validate_topic
from ..tree import Target, Topic
from .translation import diagrams_file, text_diagrams

HELP = "redraw a slide image as an SVG diagram with live text, or list a topic's diagrams"

SVG_MAX = 2 * 1024 * 1024
RASTER = (".png", ".jpg", ".jpeg", ".gif", ".webp")
KEEP_VERSIONS = 30
# The size authoring/instructions.md asks diagrams to be drawn at, or smaller.
MAX_W, MAX_H = 1200, 600


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--image", help="the slide image the SVG replaces, as the slide refers to it (assets/x.png)")
    p.add_argument("--from", dest="source", help="file holding the SVG")
    p.add_argument("--replace", action="store_true", help="overwrite a different assets/x.svg already there")


def _listing(t: Topic, r: TopicResult) -> None:
    diagrams = text_diagrams(t)
    svgs = {f"assets/{rel}" for rel, _ in diagrams}
    r.extra["diagrams"] = [{"path": f"assets/{rel}", "words": [p.text for p in phrases]} for rel, phrases in diagrams]
    r.extra["other_images"] = [rel for rel in t.slide_images() if rel not in svgs]
    r.extra["diagrams_md"] = diagrams_file(t, diagrams) if any(phrases for _, phrases in diagrams) else None


def _root_attrs(svg: bytes) -> dict[str, str]:
    """The <svg> element's attributes; DIAGRAM_INVALID unless the root is <svg>."""
    p = expat.ParserCreate(namespace_separator=" ")
    found: dict[str, dict[str, str]] = {}

    def start(name, attrs):
        if "root" not in found:
            found["root"] = {"name": name.rsplit(" ", 1)[-1], **{k.rsplit(" ", 1)[-1]: v for k, v in attrs.items()}}

    p.StartElementHandler = start
    try:
        p.Parse(svg, True)
    except expat.ExpatError as e:
        raise Fail("DIAGRAM_INVALID", f"The SVG is not well-formed XML: {e}.") from None
    root = found.get("root", {})
    if root.get("name") != "svg":
        raise Fail("DIAGRAM_INVALID", "The file is not an SVG: its root element is not <svg>.")
    return root


def _number(v: str | None) -> float | None:
    m = re.match(r"^\s*([\d.]+)\s*(px)?\s*$", v or "")
    return float(m.group(1)) if m else None


def _checks(svg: bytes, t: Topic, file: str) -> list[Diagnostic]:
    """Layout problems worth fixing before it goes to a translator; none stops the save."""
    out = []
    root = _root_attrs(svg)
    where = {"topic": t.id, "file": file}
    if "viewBox" not in root:
        out.append(Diagnostic("DIAGRAM_LAYOUT", "The <svg> has no viewBox, so it will not scale to the slide.", level="warn", **where))
    w, h = _number(root.get("width")), _number(root.get("height"))
    if (w and w > MAX_W) or (h and h > MAX_H):
        out.append(Diagnostic("DIAGRAM_LAYOUT", f"The <svg> is {w or '?'}x{h or '?'}; diagrams are drawn at {MAX_W}x{MAX_H} or smaller.",
                              level="warn", **where))
    try:
        piped = diagram.with_pipes(svg)
    except diagram.DiagramError:
        piped = []
    if piped:
        out.append(Diagnostic("DIAGRAM_LAYOUT", "A label has a | in it, which diagrams.md uses to mark a line break: the "
                              "translator's text would be split there.", level="warn", **where))
    if re.search(rb"<(\w+:)?(foreignObject|image)\b", svg):
        out.append(Diagnostic("DIAGRAM_LAYOUT", "The SVG embeds an image or HTML (<image> or <foreignObject>): any words in it "
                              "are not live text and will not be translated.", level="warn", **where))
    return out


def _repoint(text: str, old: str, new: str) -> tuple[str, int]:
    """text with every markdown image of `old` (optionally written ./old) pointing at `new`."""
    pat = re.compile(r"(!\[[^\]]*\]\(\s*)(?:\./)*" + re.escape(old) + r"(?=[\s)])")
    return pat.subn(lambda m: m.group(1) + new, text)


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    if target.level != "topic" or len(target.topics) != 1:
        raise Fail("USAGE", "diagram works on one topic.")
    t = target.topics[0]
    r = TopicResult(t.id, t.rel)
    env.results.append(r)
    if not args.image and not args.source:
        _listing(t, r)
        return
    if not (args.image and args.source):
        raise Fail("USAGE", "Give both --image (the slide image to replace) and --from (the SVG), or neither to list.")

    image = args.image
    while image.startswith("./"):
        image = image[2:]
    pure = PurePosixPath(image)
    if pure.parts[:1] != ("assets",) or ".." in pure.parts or pure.suffix.lower() not in (*RASTER, ".svg"):
        raise Fail("USAGE", f"{args.image} is not a slide image: give a PNG, JPEG, GIF, WebP or SVG under assets/, as the slide refers to it.", topic=t.id)
    svg_rel = str(pure.with_suffix(".svg"))
    shown = t.slide_images()
    # Revising a diagram already saved: named as itself, or as the image it replaced.
    revising = image not in shown and svg_rel in shown
    if image not in shown and not revising:
        raise Fail("DIAGRAM_NOT_ON_SLIDE", f"No slide in {t.rel}/topic.md shows {image}.", topic=t.id, file="topic.md",
                   hint="bcn diagram with no options lists the images the slides show.")
    revising = revising or pure.suffix.lower() == ".svg"

    source = Path(args.source)
    if not source.is_file():
        raise Fail("FS_MISSING", f"{args.source} does not exist.")
    svg = source.read_bytes()
    if len(svg) > SVG_MAX:
        raise Fail("DIAGRAM_INVALID", f"The SVG is {len(svg) // 1024} KB; a diagram is a few KB of text, so this is likely an embedded image.", topic=t.id)
    diags = _checks(svg, t, svg_rel)  # raises DIAGRAM_INVALID for something that is not an SVG
    try:
        phrases = diagram.phrases(svg)
    except diagram.DiagramError as e:
        raise Fail("DIAGRAM_INVALID", f"bcn cannot read the SVG's text: {e}", topic=t.id) from None
    words = [p.text for p in phrases if p.translatable]
    if not phrases:
        raise Fail("DIAGRAM_NO_TEXT", "The SVG has no live text: its words are outlines or paths, so it could only be translated by redrawing.",
                   topic=t.id, hint="Draw every label as a <text> element.")

    dest = t.dir / svg_rel
    if dest.is_file() and dest.read_bytes() != svg and not args.replace:
        raise Fail("DIAGRAM_EXISTS", f"{svg_rel} already exists and differs; nothing was written.", topic=t.id, file=svg_rel,
                   hint="Look at it first; save again with replace to overwrite it.")

    # Every change is worked out before anything is written.
    rewrites: list[tuple[str, Path, bytes, str]] = []
    for lang in (() if revising else ("en", "zh")):
        src = t.src(lang)
        if not src.is_file():
            continue
        old_bytes = src.read_bytes()
        text, n = _repoint(old_bytes.decode("utf-8"), image, svg_rel)
        if n:
            rewrites.append((lang, src, old_bytes, text))
        elif lang == "en":
            raise Fail("DIAGRAM_NOT_ON_SLIDE", f"{image} is shown in topic.md, but not as a markdown image bcn can repoint.", topic=t.id, file="topic.md",
                       hint=f"Change the slide to ![…]({svg_rel}) by hand.")

    if not dest.is_file() or dest.read_bytes() != svg:
        fsutil.write_bytes(dest, svg)
    for lang, src, old_bytes, text in rewrites:
        fsutil.save_with_history(src, old_bytes, keep=KEEP_VERSIONS)
        fsutil.write_text(src, text)
    diags.append(Diagnostic("DIAGRAM_SAVED", f"Saved {svg_rel}." if revising else
                            f"Saved {svg_rel}; {' and '.join(src.name for _, src, _, _ in rewrites)} now show it instead of {image}.",
                            topic=t.id, file=svg_rel))
    zh_raster = t.dir / t.lang_variant(image, "zh")
    if not revising and zh_raster.is_file():
        diags.append(Diagnostic("DIAGRAM_TRANSLATION_PENDING", f"{zh_raster.name}, the translator's version of the PNG, is no longer shown: the "
                                f"Mandarin slides now draw {pure.with_suffix('.svg').name} until its words come back translated.",
                                level="warn", topic=t.id, file=str(PurePosixPath(image).with_name(zh_raster.name))))

    # Record validation as bcn validate would, as bcn edit does: the script changed.
    cfg = load(t.root, t.module_dir)
    _, vdiags = validate_topic(cfg, t, "en")
    vr = TopicResult(t.id, t.rel, diagnostics=list(vdiags))
    vr.ok = not any(d.level == "error" for d in vdiags)
    fsutil.write_json(t.step_file("validate", "en"), Envelope("validate", t.rel, t.root).topic_envelope(vr))

    r.diagnostics.extend(diags)
    r.extra.update({"image": image, "svg": svg_rel, "words": words, "rewritten": [src.name for _, src, _, _ in rewrites],
                    "validation_errors": sum(1 for d in vdiags if d.level == "error")})
    _listing(t, r)
