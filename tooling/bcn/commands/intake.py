"""bcn intake: place pasted topic markdown into the tree, then validate it.

Identify, check, place, validate. A paste may hold a whole unit; it is split on
topic front matter. A topic not in the course map is refused, and by default an
existing topic.md that differs is never overwritten: the diff is returned instead.
--replace overwrites it anyway, for a re-send of corrected content.

--from also accepts a folder or a .zip of real topic.md files (e.g. a batch handed
over by a content creator), not just one pasted text file: every .md file found is
read and concatenated, each already carrying its own topic_id front matter, then
split and placed exactly as a single paste would be.

A topic's images come in with it, matched by filename against whatever each topic's
own slides reference (not by blindly copying everything in the source, nor by
assuming one fixed layout): first an assets/ folder sitting right beside that
topic's own .md file (the pipeline's own nested layout), then falling back to any
other file of that name found anywhere in the source, including under --assets, a
second folder or .zip supplied separately for a batch that ships its images apart
from the (often flat-named) .md files rather than nested beside them. Without this,
an image the script references would validate as missing even though it was right
there in the same upload.

Images embedded in the markdown itself as data: URIs (how a chat export or a pasted
document often carries them) are extracted into the topic's assets/ and the reference
rewritten to assets/fig-N.<ext>. They are matched by content, never by position: an
image identical to one already in the topic's assets/ keeps that file's name, so a
re-send whose figures are numbered in a different order still compares as unchanged.

Intake is for English topic.md only. A translation found in the source (a .zh.md file, a
topic whose front matter says lang: zh, or written mostly in Chinese; translators often
leave `lang: en` as they found it) never goes near topic.md: it is handed to bcn translation's
import, with the subtitles, images and diagram words returned with it, and --dry-run carries
over (that import corrects the lang and checks slide parity). A translated topic that
cannot be handed over (no topic_id) is refused, so it can never overwrite the English.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import difflib
import hashlib
import re
import shutil
import struct
import tempfile
import zipfile
import zlib
from pathlib import Path

from .. import fsutil
from ..config import load
from ..envelope import Diagnostic, Envelope, Fail, TopicResult
from ..markdown import parse
from ..rules import validate_topic
from ..state import module_context
from ..tree import TOPIC_ID_RE, Target, Topic, is_noise

HELP = "place pasted topic markdown into the tree and validate it"
FENCE = re.compile(r"^\s*(```|~~~)[\w-]*\s*$")
# A base64 image embedded where a path would be: markdown ![..](data:...) or <img src="data:...">.
# Any image type and extra parameters (;charset=...), and URL-safe base64 (-, _), as chat
# exports produce them.
DATA_URI = re.compile(r"data:image/([A-Za-z0-9.+-]+)((?:;[A-Za-z0-9=._-]+)*?);base64,"
                      r"([A-Za-z0-9+/=_\-\s]*[A-Za-z0-9+/=_\-])(?=\s*[)\"'])", re.IGNORECASE)
MIME_EXT = {"png": "png", "jpg": "jpg", "jpeg": "jpg", "gif": "gif", "webp": "webp", "svg+xml": "svg", "bmp": "bmp"}
MAGIC = [(b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"), (b"RIFF", "webp")]
FIG = re.compile(r"^fig-(\d+)\.[A-Za-z0-9]+$")
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN = re.compile(r"[A-Za-z]")


def is_translated(front: dict, filename: str = "", text: str = "") -> bool:
    """A Mandarin topic rather than an English one: named .zh.md, lang: zh, or written mostly
    in Chinese (translators leave `lang: en` as they found it). An English topic with a few
    Chinese words in it (a term, a name) stays English."""
    if filename.lower().endswith(".zh.md") or str(front.get("lang", "")).strip().strip("'\"").lower() == "zh":
        return True
    body = text.split("\n---", 1)[-1] if text.lstrip().startswith("---") else text  # past the front matter
    body = re.sub(r"\([^)]*\)|`[^`]*`", "", body)  # link targets and code are not prose
    return len(CJK.findall(body)) > len(LATIN.findall(body))


def _ext(mime: str, raw: bytes) -> str:
    """The file's real type from its first bytes; the declared type only when they say nothing."""
    for sig, ext in MAGIC:
        if raw.startswith(sig) and (ext != "webp" or raw[8:12] == b"WEBP"):
            return ext
    if b"<svg" in raw[:200]:
        return "svg"
    return MIME_EXT.get(mime.lower(), "bin")


def _png_problem(raw: bytes) -> str | None:
    """None for a structurally sound PNG (every chunk CRC matches, IDAT inflates, IEND is
    there), else what is wrong. A pasted image is often cut off part way through."""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "it is not a PNG"
    pos, idat = 8, b""
    while pos + 8 <= len(raw):
        n, typ = struct.unpack(">I4s", raw[pos:pos + 8])
        body, crc = raw[pos + 8:pos + 8 + n], raw[pos + 8 + n:pos + 12 + n]
        name = typ.decode("latin1")
        if len(body) < n or len(crc) < 4:
            return f"it is cut off in the {name} chunk"
        if zlib.crc32(typ + body) & 0xFFFFFFFF != struct.unpack(">I", crc)[0]:
            return f"its {name} chunk is corrupted"
        if typ == b"IDAT":
            idat += body
        if typ == b"IEND":
            try:
                zlib.decompress(idat)
            except zlib.error:
                return "its image data does not decompress"
            return None
        pos += 12 + n
    return "it is cut off (no end marker)"


def extract_embedded(block: str, assets_dir: Path) -> tuple[str, dict[str, bytes], list[tuple[str, str | None]], list[str]]:
    """Rewrites every data: image in `block` to an assets/ path. Returns (text, files to
    write, [(name, the existing file it matched or None)], problems). Matching is by
    content hash: an image already in `assets_dir` (or earlier in this block) reuses that
    name; a new one takes the next free fig-N, padded like the figures already there. An
    image that does not decode, or a PNG that fails its integrity check, is a problem: the
    caller must not write the topic, since the image would be lost."""
    if "data:image/" not in block:
        return block, {}, [], []
    existing: dict[str, str] = {}
    width, top = 1, 0
    if assets_dir.is_dir():
        for f in sorted(assets_dir.iterdir()):
            if f.is_file() and not is_noise(f.name):
                existing.setdefault(hashlib.sha256(f.read_bytes()).hexdigest(), f.name)
                m = FIG.match(f.name)
                if m:
                    top = max(top, int(m.group(1)))
                    width = max(width, len(m.group(1)))
    new: dict[str, bytes] = {}
    report: list[tuple[str, str | None]] = []
    problems: list[str] = []
    count = 0

    def swap(m: re.Match[str]) -> str:
        nonlocal top, count
        count += 1
        b64 = re.sub(r"\s+", "", m.group(3)).replace("-", "+").replace("_", "/")
        try:
            data = base64.b64decode(b64 + "=" * (-len(b64) % 4), validate=True)
        except (binascii.Error, ValueError):
            problems.append(f"embedded image {count} is not valid base64")
            return m.group(0)
        ext = _ext(m.group(1), data)
        bad = _png_problem(data) if ext == "png" else None
        if bad:
            problems.append(f"embedded image {count} cannot be used: {bad}")
            return m.group(0)
        digest = hashlib.sha256(data).hexdigest()
        if digest in existing:
            name = existing[digest]
            if name not in new and (name, name) not in report:
                report.append((name, name))
        else:
            top += 1
            name = f"fig-{top:0{width}d}.{ext}"
            existing[digest] = name
            new[name] = data
            report.append((name, None))
        return f"assets/{name}"

    return DATA_URI.sub(swap, block), new, report, problems


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--from", dest="source", required=True, help="file, folder or .zip holding the topic markdown")
    p.add_argument("--assets", dest="assets_source", help="optional extra folder or .zip of images, matched to each topic by filename")
    p.add_argument("--replace", action="store_true", help="overwrite a topic.md that already exists and differs, instead of refusing")
    p.add_argument("--dry-run", action="store_true", help="check and report, write nothing")


def _extract(source: str, root: Path) -> tuple[Path, Path | None]:
    """A folder is used directly (nothing to clean up); a .zip is extracted, preserving
    its own directory structure, into a fresh temp dir under root, which the caller must
    remove when done. Flattening every member to its bare filename (the previous
    behaviour) let two files that happened to share a name silently overwrite one another
    during extraction, before either was even read."""
    src = Path(source)
    if not src.exists():
        raise Fail("FS_MISSING", f"{source} does not exist.")
    if src.is_dir():
        return src, None
    if src.suffix.lower() != ".zip":
        raise Fail("USAGE", f"{source} must be a folder or a .zip.")
    tmp = Path(tempfile.mkdtemp(prefix=".intake-", dir=root))
    with zipfile.ZipFile(src) as z:
        for member in z.namelist():
            if member.endswith("/") or is_noise(Path(member).name) or "__MACOSX" in member:
                continue
            dest = tmp / member
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(member))
    return tmp, tmp


def _flat_assets(base: Path) -> dict[str, list[tuple[Path, bytes]]]:
    """Every non-.md file anywhere under base, read into memory now (base may be a temp
    dir about to be removed) and keyed by filename -- the fallback pool for a flat batch
    that ships a shared assets folder instead of nesting one beside each topic."""
    pool: dict[str, list[tuple[Path, bytes]]] = {}
    for f in base.rglob("*"):
        if f.is_file() and f.suffix.lower() != ".md" and not is_noise(f.name) and "__MACOSX" not in f.parts:
            pool.setdefault(f.name, []).append((f.relative_to(base), f.read_bytes()))
    return pool


def _read_source(source: str, root: Path) -> tuple[str, dict[str, dict[str, bytes]], dict[str, list[tuple[Path, bytes]]], Path | None]:
    """One file is read as-is (today's paste path; no assets pool, since there is no
    sibling folder to find them in). A folder or .zip has every .md file inside read and
    concatenated, so a batch of real topic.md files intakes the same way a single
    multi-topic paste does.

    Returns (text, sibling_assets, flat_assets, translations): sibling_assets maps a topic_id
    to the contents of an assets/ folder that sat right beside that topic's own .md file (read
    eagerly, since the source may be a temp dir about to be removed); flat_assets is every
    other non-.md file found anywhere in the source, keyed by filename, for a batch that
    does not nest its images per topic. translations is a temp folder of the translated files
    found, under the names bcn translation's import reads (the caller removes it), or None;
    their text is not in `text`."""
    src = Path(source)
    if not src.exists():
        raise Fail("FS_MISSING", f"{source} does not exist.")
    stage = _Translations()
    if src.is_file() and src.suffix.lower() != ".zip":
        try:
            return stage.take(src.name, src.read_text(encoding="utf-8-sig")), {}, {}, stage.dir
        except BaseException:
            stage.remove()
            raise
    base, tmp = _extract(source, root)
    try:
        files = sorted(f for f in base.rglob("*.md") if f.is_file() and not is_noise(f.name) and "__MACOSX" not in f.parts)
        if not files:
            raise Fail("INTAKE_NO_TOPICS", f"{source} has no .md files in it.")
        sibling: dict[str, dict[str, bytes]] = {}
        english: list[str] = []
        for f in files:
            text = f.read_text(encoding="utf-8-sig")
            if not (rest := stage.take(f.name, text)).strip():
                continue
            english.append(rest)
            tid = parse(f, "pasted", text=text).front.get("topic_id", "")
            adir = f.parent / "assets"
            if tid and adir.is_dir():
                sibling[tid] = {p.name: p.read_bytes() for p in sorted(adir.iterdir()) if p.is_file() and not is_noise(p.name)}
        if stage.dir is not None:
            stage.take_others(base)
        return "\n\n".join(english), sibling, _flat_assets(base), stage.dir
    except BaseException:
        stage.remove()
        raise
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


class _Translations:
    """The translated files in an intake source, staged for bcn translation's import under its
    names: a translated topic as <topic_id>.zh.md (wherever and however it was named), any
    other .zh.md by its own name (an assignment, activity or extra, or diagram words)."""

    def __init__(self) -> None:
        self.dir: Path | None = None

    def _put(self, rel: str, data: bytes) -> None:
        if self.dir is None:
            self.dir = Path(tempfile.mkdtemp(prefix="bcn-intake-zh-"))
        dest = self.dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and dest.read_bytes() != data:
            raise Fail("INTAKE_TRANSLATED", f"The source has two different translations for {rel}; nothing was imported.",
                       hint="Send only one of them.")
        dest.write_bytes(data)

    def take(self, name: str, text: str) -> str:
        """Stage what in this .md file is translated; return the rest, the English."""
        blocks = split_topics(text)
        if not blocks:
            if name.lower().endswith(".zh.md"):
                self._put(name, text.encode("utf-8"))
                return ""
            return text
        english = []
        for _, block in blocks:
            front = parse(Path("pasted.md"), "pasted", text=block).front
            tid = str(front.get("topic_id", ""))
            if is_translated(front, name, block) and TOPIC_ID_RE.match(tid):
                self._put(f"{tid}.zh.md", block.encode("utf-8"))
            else:
                english.append(block)  # a translated one without a valid topic_id is refused by run()
        return text if len(english) == len(blocks) else "\n\n".join(english)

    def take_others(self, base: Path) -> None:
        """What came back with the translations: .zh.srt files and <topic_id>.images/ folders."""
        from .translation import _returned_image
        for f in sorted(base.rglob("*")):
            if not f.is_file() or is_noise(f.name) or "__MACOSX" in f.parts:
                continue
            if f.name.lower().endswith(".zh.srt"):
                self._put(f.name, f.read_bytes())
            elif image := _returned_image(f.relative_to(base).parts):
                self._put(f"{image[0]}.images/{image[1]}", f.read_bytes())

    def remove(self) -> None:
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None


def _import_translations(env: Envelope, target: Target, folder: Path, dry_run: bool) -> None:
    """The translations in the source, through bcn translation's import (as Transfer hands
    over a translator's returns), their results added to this intake's."""
    from . import translation as xl
    sub = Envelope("translation", target.rel, target.root)
    xl._import(sub, target, str(folder), None, dry_run=dry_run)
    done = "would_translate" if dry_run else "translated"
    for r in sub.results:
        r.extra["kind"] = "translation"
        r.extra.setdefault("action", done if r.ok else f"{done}_with_problems")
    env.results.extend(sub.results)
    env.diagnostics.extend(sub.diagnostics)
    if sub.extra.get("return_to_translator"):
        env.extra["return_to_translator"] = sub.extra["return_to_translator"]


def split_topics(text: str) -> list[tuple[int, str]]:
    """Split pasted text into (first line number, topic text) blocks on topic front matter."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    starts = []
    for i, line in enumerate(lines):
        if line.strip() != "---":
            continue
        # An opening front matter delimiter: closes within a few lines and names a topic_id.
        close = next((j for j in range(i + 1, min(i + 10, len(lines))) if lines[j].strip() == "---"), None)
        if close and any(re.match(r"^\s*topic_id\s*:", w) for w in lines[i + 1:close]):
            starts.append(i)
    blocks = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(lines)
        chunk = lines[s:e]
        # Claude often wraps each topic in a code fence; drop fences at the edges only.
        while chunk and (not chunk[-1].strip() or FENCE.match(chunk[-1])):
            chunk.pop()
        blocks.append((s + 1, "\n".join(chunk).rstrip() + "\n"))
    return blocks


def run(args: argparse.Namespace, env: Envelope, target: Target) -> None:
    text, sibling_assets, flat_assets, translations = _read_source(args.source, target.root)
    if translations is not None:
        try:
            _import_translations(env, target, translations, args.dry_run)
        finally:
            shutil.rmtree(translations, ignore_errors=True)
        if not split_topics(text):
            return  # only translations: nothing for the English part to do
    if args.assets_source:
        extra_base, extra_tmp = _extract(args.assets_source, target.root)
        try:
            for name, items in _flat_assets(extra_base).items():
                flat_assets.setdefault(name, []).extend(items)
        finally:
            if extra_tmp is not None:
                shutil.rmtree(extra_tmp, ignore_errors=True)
    blocks = split_topics(text)
    if not blocks:
        raise Fail("INTAKE_NO_TOPICS", "No topic front matter (--- then topic_id: ...) was found in the pasted text.",
                   hint="Paste the markdown exactly as Claude produced it, front matter included.")
    parts = target.rel.split("/") if target.rel != "." else []
    for first_line, block in blocks:
        p = parse(Path("pasted.md"), "pasted", text=block)
        tid = p.front.get("topic_id", "")
        r = TopicResult(tid or f"line {first_line}", target.rel)
        env.results.append(r)
        if not TOPIC_ID_RE.match(tid):
            r.diagnostics.append(Diagnostic("MD_TOPIC_ID_FORMAT", f"The topic starting at pasted line {first_line} has topic_id '{tid}'.",
                                            file="pasted", line=first_line))
            r.ok = False
            continue
        if is_translated(p.front, text=block):
            # Never compared with, or written over, the English topic.md.
            r.diagnostics.append(Diagnostic("INTAKE_TRANSLATED", f"{tid} is a translation (its front matter says lang: zh, or it is "
                                            "written mostly in Chinese); intake only takes English topic.md, so nothing was written.",
                                            topic=tid, hint="Send it as a file named <topic_id>.zh.md in a folder or .zip; it is then "
                                            "imported as the topic's Mandarin slides."))
            r.extra["action"] = "refused"
            r.ok = False
            continue
        m, u, c = tid.split("-")
        t = Topic(target.root, m, u, c)
        r.rel = t.rel
        r.extra["path"] = f"{t.rel}/topic.md"
        block, embedded, extracted, problems = extract_embedded(block, t.assets)
        if problems:
            for msg in problems:
                r.diagnostics.append(Diagnostic("INTAKE_IMAGE_CORRUPT", f"{tid}: {msg}; nothing was written.", topic=tid,
                                                hint="Ask for the topic file itself (attached, not pasted), or the image on its own."))
            r.extra["action"] = "refused"
            r.ok = False
            continue
        if extracted:
            p = parse(Path("pasted.md"), "pasted", text=block)
            sibling_assets.setdefault(tid, {}).update(embedded)
            for name, matched in extracted:
                r.diagnostics.append(Diagnostic(
                    "INTAKE_IMAGE_EXTRACTED",
                    f"An image embedded in the markdown {'matches the existing' if matched else 'was extracted to'} assets/{name}.",
                    topic=tid, file=f"assets/{name}"))
        if parts and (parts[0] != m or (len(parts) > 1 and parts[1] != u) or (len(parts) > 2 and parts[2] != c)):
            r.diagnostics.append(Diagnostic("INTAKE_NOT_IN_MAP", f"{tid} is outside {target.rel}, where this paste was aimed.", topic=tid))
            r.ok = False
            continue
        if not (target.root / m / "course-map.md").is_file() or module_context(target.root, m).course_map.find(u, c) is None:
            r.diagnostics.append(Diagnostic("INTAKE_NOT_IN_MAP", f"{tid} is not in {m}/course-map.md.", topic=tid,
                                            hint="Add it to the course map first, or check the topic_id."))
            r.extra["action"] = "refused"
            r.ok = False
            continue
        dest = t.src("en")
        if dest.exists():
            current = dest.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            if current.rstrip() == block.rstrip():
                r.extra["action"] = "unchanged"
                r.diagnostics.append(Diagnostic("INTAKE_UNCHANGED", f"{t.rel}/topic.md already holds this text.", topic=tid))
            else:
                diff = "".join(difflib.unified_diff(current.splitlines(True), block.splitlines(True),
                                                    fromfile=f"{t.rel}/topic.md (on disk)", tofile="pasted"))
                r.extra["diff"] = diff
                if not args.replace:
                    r.extra["action"] = "exists_differs"
                    r.diagnostics.append(Diagnostic("INTAKE_EXISTS_DIFFERS", f"{t.rel}/topic.md exists and differs from the paste; nothing was written.",
                                                    topic=tid, file="topic.md", data={"diff": diff},
                                                    hint="Review the diff, or pass --replace (the UI: tick Replace) to overwrite it."))
                    r.ok = False
                    continue
                if args.dry_run:
                    r.extra["action"] = "would_replace"
                else:
                    fsutil.write_text(dest, block)
                    r.extra["action"] = "replaced"
                    r.diagnostics.append(Diagnostic("INTAKE_REPLACED", f"{t.rel}/topic.md existed and differed; replaced because --replace was set.",
                                                    topic=tid, file="topic.md", data={"diff": diff}))
        elif args.dry_run:
            r.extra["action"] = "would_write"
        else:
            fsutil.write_text(dest, block)
            r.extra["action"] = "written"
            r.diagnostics.append(Diagnostic("INTAKE_WRITTEN", f"Wrote {t.rel}/topic.md.", topic=tid, file="topic.md"))
        # The topic's own images: matched by filename against what its own slides
        # reference, not copied wholesale, so a shared assets pool with other topics'
        # images in it doesn't pull in anything this topic doesn't actually use. Placed
        # before validate runs below, so a reference to one of them doesn't report as
        # missing just because this intake also happened to bring the image in.
        if not args.dry_run and r.extra.get("action") in ("written", "unchanged", "replaced"):
            referenced = sorted({Path(im.path).name for s in p.slides for im in s.images})
            for name in referenced:
                data = sibling_assets.get(tid, {}).get(name)
                if data is None:
                    candidates = flat_assets.get(name)
                    if not candidates:
                        continue
                    if len({bytes(d) for _, d in candidates}) > 1:
                        where = ", ".join(str(cp) for cp, _ in candidates)
                        r.diagnostics.append(Diagnostic("INTAKE_ASSET_AMBIGUOUS",
                                                        f"'{name}' matched more than one differing file in the source ({where}); used the first.",
                                                        topic=tid, file=f"assets/{name}"))
                    data = candidates[0][1]
                fsutil.write_bytes(t.assets / name, data)
                r.diagnostics.append(Diagnostic("INTAKE_ASSET_WRITTEN", f"Wrote {t.rel}/assets/{name}.", topic=tid, file=f"assets/{name}"))
        # Validate in place, exactly as bcn validate would, and record it as that step's result.
        if dest.exists():
            cfg = load(t.root, t.module_dir)
            _, diags = validate_topic(cfg, t, "en")
            vr = TopicResult(tid, t.rel, diagnostics=diags)
            vr.ok = not any(d.level == "error" for d in diags)
            if not args.dry_run:
                venv = Envelope("validate", t.rel, t.root)
                fsutil.write_json(t.step_file("validate", "en"), venv.topic_envelope(vr))
            r.extra["validate_ok"] = vr.ok
            r.diagnostics.extend(diags)
        r.ok = not any(d.level == "error" for d in r.diagnostics)
    env.extra["topics_found"] = len(blocks)
