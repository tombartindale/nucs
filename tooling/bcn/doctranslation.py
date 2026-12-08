"""Which English a module document's Mandarin was translated from, so status can say when the
English has changed since: the translation is then out of date.

Covers the documents that go to the translator (assignment briefs, unit activities and
additional documents). <module>/translation.json holds, per English document (by its path
in the module, e.g. "U01/activity.md"):

  sent        the English as the latest translator export sent it, until a translation of
              it comes back (bcn translation --export, or a Transfer export with translator
              parts)
  translated  the English the Mandarin now in place was made from: at import, what was sent
              if anything is outstanding, else the English as it is then

Each is a hash of the English text, not of the file: line endings, a BOM and trailing
whitespace don't count, and nor do the brief's cover fields (cover.KEYS: the run's dates,
tutor and so on), which staff fill in after translation and the Mandarin PDF takes from the
English anyway. A translation from before this record existed has no entry: its staleness is
unknown (None), not assumed.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:  # not POSIX: no other process to race with in practice
    fcntl = None  # type: ignore[assignment]

from . import cover, fsutil

RECORD = "translation.json"
TRANSLATED_DOC_RE = re.compile(r"^(?:assignment-\d+|U\d{2}/activity|(?:U\d{2}/)?extra-[A-Za-z0-9_-]+)\.md$")
_COVER_LINE = re.compile(r"^\s*(" + "|".join(map(re.escape, cover.KEYS)) + r")\s*:")


def record_path(mdir: Path) -> Path:
    return mdir / RECORD


def is_translated_doc(rel: str) -> bool:
    """An English document (path in the module) that goes to the translator."""
    return bool(TRANSLATED_DOC_RE.fullmatch(rel))


def english_hash(path: Path) -> str | None:
    """The hash of what a translation of this English document depends on, or None if unreadable."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    if lines and lines[0] == "---":
        end = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
        if end is not None:
            lines = [lines[0]] + [x for x in lines[1:end] if not _COVER_LINE.match(x)] + lines[end:]
    return hashlib.sha256("\n".join(lines).strip().encode("utf-8")).hexdigest()


@contextlib.contextmanager
def _locked(mdir: Path) -> Iterator[None]:
    """Hold the module's record while reading and rewriting it: the app runs jobs on different
    documents of one module at once (two dropped activities), and each rewrites this file."""
    if fcntl is None:
        yield
        return
    with open(mdir / ".translation.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _load(mdir: Path) -> dict:
    rec = fsutil.read_json(record_path(mdir)) or {}
    rec.setdefault("documents", {})
    return rec


def record_sent(mdir: Path, rels: list[str], batch: str, at: str) -> None:
    """The English of each document as a translator export sends it. English the Mandarin in
    place was already made from is not news: every translator batch carries the module's
    documents, and recording those would make a later return take this old English as its
    source, though it was made from newer English sent some other way (one dropped file)."""
    with _locked(mdir):
        _record_sent(mdir, rels, batch, at)


def _record_sent(mdir: Path, rels: list[str], batch: str, at: str) -> None:
    rec = _load(mdir)
    changed = False
    for rel in rels:
        h = english_hash(mdir / rel)
        if not h:
            continue
        entry = rec["documents"].setdefault(rel, {})
        if (entry.get("translated") or {}).get("sha256") == h:
            changed = entry.pop("sent", None) is not None or changed
        else:
            entry["sent"] = {"sha256": h, "batch": batch, "at": at}
            changed = True
    if changed:
        fsutil.write_json(record_path(mdir), rec)


def record_translated(mdir: Path, rel: str, at: str) -> None:
    """A Mandarin translation of rel (the English, e.g. "assignment-1.md") was just placed."""
    with _locked(mdir):
        _record_translated(mdir, rel, at)


def _record_translated(mdir: Path, rel: str, at: str) -> None:
    rec = _load(mdir)
    entry = rec["documents"].setdefault(rel, {})
    sent = entry.pop("sent", None)
    h = sent["sha256"] if sent else english_hash(mdir / rel)
    if not h:
        return
    entry["translated"] = {"sha256": h, "at": at, **({"batch": sent["batch"]} if sent else {})}
    fsutil.write_json(record_path(mdir), rec)


def stale(mdir: Path, rel: str, record: dict | None = None) -> bool | None:
    """Whether the Mandarin of rel was made from different English than it has now: None when
    there is no translation, or no record of what it was made from."""
    if not (mdir / (rel[:-len(".md")] + ".zh.md")).is_file():
        return None
    rec = record if record is not None else _load(mdir)
    made_from = (rec.get("documents", {}).get(rel) or {}).get("translated")
    if not made_from:
        return None
    now = english_hash(mdir / rel)
    return None if now is None else now != made_from["sha256"]
