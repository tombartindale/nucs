"""bcn render: topic markdown to a numbered PNG sequence and a PDF, via pinned Marp."""

from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
from pathlib import Path

from .. import diagram, fsutil, tools
from ..config import Config, Theme, load_theme, resolve_theme_name
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..markdown import IMAGE_RE, ParsedTopic, parse
from ..progress import TopicProgress, run as run_proc
from ..runner import require_input, require_step, run_topics, try_skip
from ..tree import Target, Topic
from ..media import ffmpeg
from .script import handout_html, print_page

HANDOUT_WIDTH = 1280  # px: the handout's slide images

HELP = "markdown to slide images and PDF"


def add_args(p: argparse.ArgumentParser) -> None:
    pass


def _yaml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


FONT_MIME = {".otf": "font/otf", ".ttf": "font/ttf", ".woff": "font/woff", ".woff2": "font/woff2"}
WIDE_DIAGRAM_TEXT = 1.15  # a translated diagram label this much wider than the English is flagged


def _font_stack(theme: Theme, lang: str) -> str:
    return ", ".join(f'"{f}"' if " " in f and f not in ("sans-serif", "serif") else f for f in theme.fonts[lang])


_BOLD = re.compile(rb"""font-weight\s*[:=]\s*["']?\s*(?:bold|bolder|[6-9]00)""", re.I)


def diagram_css(theme: Theme, lang: str, bold: bool = True) -> str | None:
    """CSS that sets every piece of a diagram's text in the theme's font for lang, with the font
    files embedded as data: URLs. A diagram is drawn as an <img>, which cannot see the page's
    @font-face fonts or (on the server) any system Chinese font; fonts embedded in the SVG
    itself it can use. None for English, whose diagrams keep the fonts they were drawn with,
    or when the theme carries no font files for lang. bold=False leaves out the bold faces
    (each Noto Sans SC face is about 8 MB) for a diagram that uses no bold."""
    if lang == "en":
        return None
    faces = [f for f in theme.font_faces or [] if f["family"] in theme.fonts[lang] and (bold or int(f.get("weight", 400)) < 600)]
    if not faces:
        return None
    rules = ""
    for f in faces:
        path = theme.dir / f["file"]
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        mime = FONT_MIME.get(path.suffix.lower(), "application/octet-stream")
        rules += f'@font-face {{ font-family: "{f["family"]}"; src: url("data:{mime};base64,{data}"); font-weight: {f.get("weight", 400)}; }} '
    return rules + f"text, tspan, textPath {{ font-family: {_font_stack(theme, lang)} !important; }}"


def prepare_diagrams(t: Topic, p: ParsedTopic, theme: Theme, lang: str, work: Path) -> dict[str, Path]:
    """For each slide diagram with live text in this language's render (assets/x.zh.svg, or the
    English where there is no translation), a copy in work/diagrams/ that carries the theme's
    fonts (diagram_css). Keyed by the path topic.md gives (assets/x.svg)."""
    out: dict[str, Path] = {}
    css: dict[bool, str | None] = {}
    for s in p.slides:
        for im in s.images:
            path = im.path
            while path.startswith("./"):
                path = path[2:]
            if path in out or not path.startswith("assets/") or not path.lower().endswith(".svg"):
                continue
            src = t.asset(path, lang)
            data = src.read_bytes() if src.is_file() else b""
            if not diagram.has_text(data):
                continue
            bold = bool(_BOLD.search(data))
            if bold not in css:
                css[bold] = diagram_css(theme, lang, bold)
            if css[bold] is None:
                return {}
            dest = work / "diagrams" / f"{len(out) + 1:02d}.svg"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(diagram.with_style(data, css[bold]))
            out[path] = dest
    return out


def check_diagram_widths(t: Topic, r: TopicResult, tl, diagrams: dict[str, Path], lang: str) -> None:
    """Warn for each translated label that came out much wider than its English (it may no
    longer fit its box). Measured in the pinned Chrome, each diagram drawn as it renders."""
    pairs = [(path, t.dir / path, styled) for path, styled in diagrams.items() if t.asset(path, lang) != t.dir / path]
    if not pairs:
        return
    jobs = [str(f) for _, en, zh in pairs for f in (en, zh)]
    code, out, err = run_proc([tl.node or "node", str(tools.NODE_DIR / "diagram.mjs"), *jobs],
                              env={"CHROME_PATH": tl.chrome or ""}, cwd=str(tools.NODE_DIR), timeout=300)
    lines = [ln for ln in out.strip().splitlines() if ln.startswith("[")]
    if code != 0 or len(lines) != len(jobs):
        r.diagnostics.append(Diagnostic("RENDER_DIAGRAM_TEXT_WIDE", "The translated diagrams' text could not be measured, so it "
                                        "was not checked for fit.", level="info", topic=t.id, lang=lang, data={"stderr": err[-500:]}))
        return
    for i, (path, en, zh) in enumerate(pairs):
        en_w, zh_w = json.loads(lines[2 * i]), json.loads(lines[2 * i + 1])
        en_words, zh_words = diagram.strings(en.read_bytes()), diagram.strings(t.asset(path, lang).read_bytes())
        for k, (a, b) in enumerate(zip(en_w, zh_w)):
            if a > 0 and b > a * WIDE_DIAGRAM_TEXT and b - a > 4:
                label = zh_words[k] if k < len(zh_words) else "?"
                english = en_words[k] if k < len(en_words) else "?"
                r.diagnostics.append(Diagnostic(
                    "RENDER_DIAGRAM_TEXT_WIDE",
                    f"{t.asset(path, lang).relative_to(t.dir)}: \"{label}\" is {round(100 * (b / a - 1))}% wider than "
                    f"the English \"{english}\", so it may not fit its box.",
                    level="warn", topic=t.id, lang=lang, file=str(t.asset(path, lang).relative_to(t.dir)),
                    hint="Ask the translator for a shorter wording, or have the diagram redrawn with more room."))


def marp_source(p: ParsedTopic, theme: Theme, lang: str, safe_right: float | None = None,
                topic: Topic | None = None, diagrams: dict[str, Path] | None = None) -> str:
    """Our front matter out, Marp's in, narration stripped, asset paths rebased.

    Marp directives never go in files humans edit; they are generated here.

    safe_right overrides theme.safe_right (default None: use the theme's own value, the
    render bcn compose's side_by_side arrangement uses). bcn render also builds a second,
    full-bleed pass with safe_right=1.0 (reserve nothing), for every other arrangement, which
    doesn't confine the presenter to a fixed in-frame column.
    """
    fonts = _font_stack(theme, lang)
    size = theme.content_font_size.get(lang)
    faces = "".join(
        f"@font-face {{ font-family: \"{f['family']}\"; src: url(\"{(theme.dir / f['file']).as_uri()}\"); font-weight: {f.get('weight', 400)}; }} "
        for f in theme.font_faces or [])
    # The width of the strip reserved on the right, not where it starts: safe_area.right in
    # theme.toml is "keep clear from this fraction of the width onward", e.g. 0.5 reserves
    # the right half, so the padding is the remaining fraction of the frame.
    safe_right_px = round(theme.width * (1 - (safe_right if safe_right is not None else theme.safe_right)))
    style = faces + f"section {{ font-family: {fonts}; --bcn-safe-bottom: {theme.safe_bottom}px; --bcn-safe-right: {safe_right_px}px;"
    if size:
        style += f" --bcn-font-size: {size}px;"
    style += " }"
    style += f" section h1, section h2, section h3 {{ font-weight: {theme.title_weight}; }}"
    if lang == "zh":
        style += " section { word-break: normal; line-break: strict; }"
    body = p.stripped_body()
    # The temp file lives in build/.render-<lang>/, two levels below the topic.
    # Rewrite the path by its span, not by text search: the markup may be `(<assets/a b.png>)`.
    def rebase(m: re.Match) -> str:
        path = m.group(2)
        while path.startswith("./"):  # validation accepts `./assets/x.png` too
            path = path[2:]
        if not path.startswith("assets/"):
            return m.group(0)
        a, b = m.span(2)
        s = m.start()
        if diagrams and path in diagrams:  # the diagram's copy with the theme's fonts, beside deck.md
            return m.group(0)[:a - s] + diagrams[path].parent.name + "/" + diagrams[path].name + m.group(0)[b - s:]
        if topic is not None:  # a translated image, when the topic has one (Topic.asset)
            path = topic.asset(path, lang).relative_to(topic.dir).as_posix()
        return m.group(0)[:a - s] + "../../" + path + m.group(0)[b - s:]
    body = IMAGE_RE.sub(rebase, body)
    fm = [
        "---",
        "marp: true",
        f"theme: {theme.name}",
        f"lang: {'zh-Hans' if lang == 'zh' else 'en'}",
        f"title: {_yaml_str(p.front.get('title', ''))}",
        "style: " + _yaml_str(style),
        "---",
        "",
    ]
    return "\n".join(fm) + body


def render_topic(t: Topic, r: TopicResult, tp: TopicProgress, cfg: Config, lang: str, theme_flag: str | None,
                 force: bool) -> None:
    src = t.src(lang)
    require_input(t, src, lang)
    inputs = [src] + ([t.src("en")] if lang != "en" else [])
    require_step(t, "validate", lang, inputs, f"bcn validate{' --lang ' + lang if lang != 'en' else ''}")
    theme = load_theme(t.root, resolve_theme_name(cfg, theme_flag))
    p = parse(src, src.name, t.id)
    n = len(p.slides)
    assets = [t.asset(im.path, lang) for s in p.slides for im in s.images]
    outputs = ([t.slides_dir(lang) / t.slide_name(i, lang) for i in range(1, n + 1)]
               + [t.slides_dir(lang, full_bleed=True) / t.slide_name(i, lang) for i in range(1, n + 1)]
               + [t.deck_pdf(lang)]
               + ([t.handout_pdf()] if lang == "en" else []))
    step_inputs = inputs + assets + theme.files()
    # Every slide image needs its own translation: until it is in, the slide draws the English
    # one, and status holds this language short of rendered (Topic.images_missing).
    if lang != "en" and (missing := t.images_missing(lang)):
        r.diagnostics.append(Diagnostic("XL_IMAGES_MISSING",
                                        f"{len(missing)} slide image{'' if len(missing) == 1 else 's'} still to translate: {', '.join(missing)}.",
                                        topic=t.id, lang=lang, level="warn",
                                        hint="Upload the Mandarin of each on the Transfer page or the topic's Slides tab, named as the English; "
                                             "one with no words is returned unchanged."))
    if try_skip(t, r, "render", lang, outputs, step_inputs, force):
        return
    # ffmpeg (English only) scales the slides down for the handout.
    tl = tools.require(cfg, "marp", "chrome", *(["ffmpeg"] if lang == "en" else []))
    for a in assets:
        require_input(t, a, lang)

    work = t.build / f".render-{lang}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        deck_md = work / "deck.md"
        diagrams = prepare_diagrams(t, p, theme, lang, work)
        deck_md.write_text(marp_source(p, theme, lang, topic=t, diagrams=diagrams), encoding="utf-8")
        env = {"CHROME_PATH": tl.chrome or ""}
        base = [tl.node or "node", tl.marp or "", "--no-config-file", "--theme-set", str(theme.dir), "--allow-local-files"]
        scale = theme.image_scale
        seen = [0]

        def on_png(line: str) -> None:
            if re.search(r"=> .*\.\d{3}\.png", line):
                seen[0] += 1
                tp.update(60.0 * seen[0] / max(n, 1), f"slide {seen[0]}/{n}")

        tp.update(1, "rendering slides")
        cmd = base + ["--images", "png"] + (["--image-scale", str(scale)] if scale else []) + ["-o", str(work / "deck.png"), str(deck_md)]
        code, out, err = run_proc(cmd, env=env, cwd=str(t.dir), on_stdout_line=on_png,
                                     on_stderr_line=on_png, timeout=600)
        if code != 0:
            raise Fail("RENDER_FAILED", f"Marp PNG export failed (exit {code}).", file=src.name, data={"stderr": err[-2000:]},
                       hint="See data.stderr. Check the pinned Chrome runs and the theme CSS is valid.")
        tp.update(60, "rendering PDF")
        code, out, err = run_proc(base + ["--pdf", "-o", str(work / "deck.pdf"), str(deck_md)], env=env, cwd=str(t.dir), timeout=600)
        if code != 0 or not (work / "deck.pdf").is_file():
            raise Fail("RENDER_FAILED", f"Marp PDF export failed (exit {code}).", file=src.name, data={"stderr": err[-2000:]})

        pngs = sorted(work.glob("deck.*.png"))
        numbers = [int(m.group(1)) for x in pngs if (m := re.match(r"deck\.(\d{3})\.png$", x.name))]
        if numbers != list(range(1, len(numbers) + 1)) or len(numbers) != n:
            raise Fail("RENDER_SLIDE_COUNT", f"Marp produced {len(numbers)} slide images {numbers[:3]}…; the source has {n} slides.",
                       file=src.name, hint="A stray --- or an empty slide usually causes this.")
        if lang != "en":
            en_n = len(parse(t.src("en"), "topic.md", t.id).slides)
            if n != en_n:
                raise Fail("RENDER_SLIDE_COUNT", f"Mandarin render has {n} slides; English has {en_n}.", file=src.name)
        for i, png in enumerate(pngs, 1):
            dims = fsutil.png_size(png)
            want = (int(theme.width * (scale or 1)), int(theme.height * (scale or 1)))
            if dims != want:
                raise Fail("RENDER_RESOLUTION", f"Slide {i} rendered at {dims}; the theme declares {want}.", slide=i,
                           file=f"themes/{theme.name}/theme.toml")

        tp.update(80, "measuring overflow")
        code, out, err = run_proc([tl.node or "node", str(tools.NODE_DIR / "measure.mjs"), str(deck_md), str(theme.css),
                                   str(theme.width), str(theme.height), str(theme.safe_bottom), str(work / "deck.html")],
                                  env=env, cwd=str(tools.NODE_DIR), timeout=300)
        if code != 0:
            raise Fail("RENDER_FAILED", f"Overflow measurement failed (exit {code}).", data={"stderr": err[-2000:]})
        measured = json.loads(out.strip().splitlines()[-1])
        level = "error" if lang != "en" else "warn"  # advisory for English, blocking for Mandarin
        flagged: list[int] = []
        for issue in measured["issues"]:
            s = issue["slide"]
            line = p.slides[s - 1].start_line if s <= n else None
            what = f"<{issue['element']}> \"{issue['text']}\""
            if issue["kind"] == "safe_area":
                msg = f"Slide {s}: {what} reaches y={issue['bottom']}px, inside the subtitle safe area (starts at {issue['limit']}px)."
                code_ = "RENDER_SAFE_AREA"
            elif "right" in issue:
                msg = f"Slide {s}: {what} overflows the content box to the right ({issue['right']}px > {issue['limit']}px)."
                code_ = "RENDER_OVERFLOW"
            else:
                msg = f"Slide {s}: {what} overflows the content box (bottom {issue['bottom']}px > {issue['limit']}px)."
                code_ = "RENDER_OVERFLOW"
            r.diagnostics.append(Diagnostic(code_, msg, level=level, topic=t.id, lang=lang, file=src.name, line=line,
                                            slide=s, hint="Shorten the text, split the slide in both languages, or reduce the image.",
                                            data=issue))
            flagged.append(s)

        if diagrams:
            tp.update(85, "checking the diagrams' text fits")
            check_diagram_widths(t, r, tl, diagrams, lang)

        # Place outputs: every slide atomically, then remove any leftovers beyond the new count.
        dest = t.slides_dir(lang)
        dest.mkdir(parents=True, exist_ok=True)
        for i, png in enumerate(pngs, 1):
            with fsutil.atomic_path(dest / t.slide_name(i, lang)) as tmp:
                shutil.copyfile(png, tmp)
        keep = {t.slide_name(i, lang) for i in range(1, n + 1)}
        for old in t.slide_pngs(lang):
            if old.name not in keep:
                old.unlink()
        with fsutil.atomic_path(t.deck_pdf(lang)) as tmp:
            shutil.copyfile(work / "deck.pdf", tmp)
        with fsutil.atomic_path(t.render_html(lang)) as tmp:
            shutil.copyfile(work / "deck.html", tmp)

        # A second slide render, with no presenter-column safe area reserved: bcn compose
        # uses this one for every arrangement except side_by_side, which doesn't confine the
        # presenter to a fixed in-frame column, so the reserved-mode render above would leave
        # an empty strip with nothing sitting over it. Images only: no PDF (never delivered,
        # never read outside bcn compose), and no overflow re-measurement (a wider content
        # box than the one just checked above, same font size and vertical budget, cannot
        # newly overflow).
        tp.update(90, "rendering full-bleed slides")
        full_deck_md = work / "deck-full.md"
        full_deck_md.write_text(marp_source(p, theme, lang, safe_right=1.0, topic=t, diagrams=diagrams), encoding="utf-8")
        full_cmd = base + ["--images", "png"] + (["--image-scale", str(scale)] if scale else []) + ["-o", str(work / "deckfull.png"), str(full_deck_md)]
        code, out, err = run_proc(full_cmd, env=env, cwd=str(t.dir), timeout=600)
        if code != 0:
            raise Fail("RENDER_FAILED", f"Marp full-bleed PNG export failed (exit {code}).", file=src.name, data={"stderr": err[-2000:]},
                       hint="See data.stderr. Check the pinned Chrome runs and the theme CSS is valid.")
        full_pngs = sorted(work.glob("deckfull.*.png"))
        full_numbers = [int(m.group(1)) for x in full_pngs if (m := re.match(r"deckfull\.(\d{3})\.png$", x.name))]
        if full_numbers != list(range(1, len(full_numbers) + 1)) or len(full_numbers) != n:
            raise Fail("RENDER_SLIDE_COUNT", f"Marp's full-bleed pass produced {len(full_numbers)} slide images; the reserved pass produced {n}.",
                       file=src.name)
        for i, png in enumerate(full_pngs, 1):
            dims = fsutil.png_size(png)
            want = (int(theme.width * (scale or 1)), int(theme.height * (scale or 1)))
            if dims != want:
                raise Fail("RENDER_RESOLUTION", f"Full-bleed slide {i} rendered at {dims}; the theme declares {want}.", slide=i,
                           file=f"themes/{theme.name}/theme.toml")
        full_dest = t.slides_dir(lang, full_bleed=True)
        full_dest.mkdir(parents=True, exist_ok=True)
        for i, png in enumerate(full_pngs, 1):
            with fsutil.atomic_path(full_dest / t.slide_name(i, lang)) as tmp:
                shutil.copyfile(png, tmp)
        for old in t.slide_pngs(lang, full_bleed=True):
            if old.name not in keep:
                old.unlink()

        # The handout: each slide with what is said over it, for the translator's batch
        # (bcn translation --export). English only: the Mandarin sources carry no narration.
        # The full-bleed images, so no slide has an empty presenter column down one side.
        # Scaled to 1280 wide and JPEG'd first: the full-size PNGs would make it several MB a
        # topic, and a batch carries a whole module's worth. Still sharp at A4 width.
        if lang == "en":
            tp.update(95, "printing the handout")
            ffmpeg(tl, ["-start_number", "1", "-i", str(full_dest / t.slide_name(1, lang).replace("-s01.png", "-s%02d.png")),
                        "-vf", f"scale={HANDOUT_WIDTH}:-2", "-q:v", "3", str(work / "handout-%02d.jpg")], duration=None)
            page = work / "handout.html"
            page.write_text(handout_html(t, p, [work / f"handout-{i:02d}.jpg" for i in range(1, n + 1)], theme),
                            encoding="utf-8")
            print_page(tl, page, t.handout_pdf(), f"{t.id} · {p.front.get('title', '')} · slides and narration", src.name)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    for i in range(1, n + 1):
        r.artifacts.append(Envelope.artifact_for(t.root, dest / t.slide_name(i, lang), "slide"))
        r.artifacts.append(Envelope.artifact_for(t.root, full_dest / t.slide_name(i, lang), "slide_full"))
    r.artifacts.append(Envelope.artifact_for(t.root, t.deck_pdf(lang), "deck"))
    if lang == "en":
        r.artifacts.append(Envelope.artifact_for(t.root, t.handout_pdf(), "handout"))
    r.extra.update({
        "slides": n,
        "theme": theme.name,
        "marp_cli": tools.MARP_CLI_VERSION,
        "chrome": tl.versions.get("chrome") if tl.versions else None,
        "overflow_slides": sorted(set(flagged)),
        "resolution": [theme.width, theme.height],
        "safe_bottom": theme.safe_bottom,
    })
    tp.update(100, "done")


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    def fn(t: Topic, r: TopicResult, tp: TopicProgress, cfg: Config) -> None:
        render_topic(t, r, tp, cfg, args.lang, args.theme, args.force)

    run_topics(env, target, "render", args.lang, fn, jobs=args.jobs)
