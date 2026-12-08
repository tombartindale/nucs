// Text helpers for the Mandarin QA screen: reading subtitle files into cues, lining the English
// up beside the Mandarin, and finding where an agreed change (QaMemory) applies again.
import type { QaMemory } from '@beacon/shared';

export interface Cue { start: number; end: number; text: string }
/** One row of the side-by-side table: a Mandarin cue and the English it translates. */
export interface CuePair { start: number; end: number; zh: string; en: string }

const TIME = /(\d+):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[.,](\d{1,3})/;
const secs = (h: string, m: string, s: string, ms: string) => +h * 3600 + +m * 60 + +s + +ms.padEnd(3, '0') / 1000;

/** SRT or WebVTT text to cues. Markup is dropped and line breaks inside a cue become spaces. */
export function parseCues(text: string): Cue[] {
  const out: Cue[] = [];
  for (const block of text.replace(/\r\n?/g, '\n').split(/\n{2,}/)) {
    const lines = block.split('\n');
    const i = lines.findIndex((l) => TIME.test(l));
    if (i < 0) continue;
    const m = TIME.exec(lines[i])!;
    const body = lines.slice(i + 1).map((l) => l.replace(/<[^>]+>/g, '').trim()).filter(Boolean);
    // Mandarin needs no space where an English line break would have one.
    const joined = body.reduce((acc, l) => (!acc ? l : /[　-鿿＀-￯]$/.test(acc) || /^[　-鿿＀-￯]/.test(l) ? acc + l : `${acc} ${l}`), '');
    out.push({ start: secs(m[1], m[2], m[3], m[4]), end: secs(m[5], m[6], m[7], m[8]), text: joined });
  }
  return out;
}

/** The Mandarin cues with their English beside them. The translation follows the English cue for
 *  cue, so equal counts pair by position (robust to a timing offset between the two files);
 *  otherwise each Mandarin cue takes the English it overlaps in time. */
export function pairCues(zh: Cue[], en: Cue[]): CuePair[] {
  if (zh.length === en.length) return zh.map((z, i) => ({ start: z.start, end: z.end, zh: z.text, en: en[i].text }));
  return zh.map((z) => ({
    start: z.start, end: z.end, zh: z.text,
    en: en.filter((e) => e.start < z.end && e.end > z.start).map((e) => e.text).join(' '),
  }));
}

// -- agreed changes -------------------------------------------------------------------------------

function bigrams(s: string): Map<string, number> {
  const m = new Map<string, number>();
  const t = s.replace(/\s+/g, '');
  if (t.length === 1) m.set(t, 1);
  for (let i = 0; i < t.length - 1; i++) { const g = t.slice(i, i + 2); m.set(g, (m.get(g) || 0) + 1); }
  return m;
}
/** Dice similarity over character pairs: Mandarin has no word breaks, so compare by characters. */
export function charSimilarity(a: string, b: string): number {
  const x = bigrams(a), y = bigrams(b);
  let both = 0, total = 0;
  for (const [g, n] of x) { both += Math.min(n, y.get(g) || 0); total += n; }
  for (const n of y.values()) total += n;
  return total ? (2 * both) / total : 0;
}
/** Dice similarity over English words, for "is this the same context". */
export function wordSimilarity(a: string, b: string): number {
  const words = (s: string) => new Set(s.toLowerCase().match(/[a-z0-9']+/g) || []);
  const x = words(a), y = words(b);
  if (!x.size || !y.size) return 0;
  let both = 0;
  for (const w of x) if (y.has(w)) both++;
  return (2 * both) / (x.size + y.size);
}

const SIMILAR = 0.6;     // close enough wording to show the earlier change for checking
const SAME_CONTEXT = 0.5; // English close enough to call it the same context

/** exact: the agreed original appears, in the same context: offer the agreed wording as it is.
 *  check: the original appears in a different context, or something close to it appears: show
 *  the earlier change so a reviewer can decide. */
export interface MemoryMatch { memory: QaMemory; kind: 'exact' | 'check'; found: string }

/** Where the agreed changes apply to one line of Mandarin (with its English, when known). A
 *  line already using the agreed wording is left alone. */
export function memoryMatches(zh: string, en: string | null, memory: QaMemory[]): MemoryMatch[] {
  const out: MemoryMatch[] = [];
  for (const m of memory) {
    if (zh.includes(m.replacement) && !zh.includes(m.original)) continue;
    if (zh.includes(m.original)) {
      const sameContext = !m.context || !en || wordSimilarity(m.context, en) >= SAME_CONTEXT;
      out.push({ memory: m, kind: sameContext ? 'exact' : 'check', found: m.original });
      continue;
    }
    // Something like it: the best window of about the same length.
    const n = [...m.original].length;
    if (n < 2) continue;
    const chars = [...zh];
    let best = 0, at = '';
    for (const len of [n - 1, n, n + 1]) {
      if (len < 2) continue;
      for (let i = 0; i + len <= chars.length; i++) {
        const w = chars.slice(i, i + len).join('');
        const s = charSimilarity(m.original, w);
        if (s > best) { best = s; at = w; }
      }
    }
    if (best >= SIMILAR && !at.includes(m.replacement) && !m.replacement.includes(at)) out.push({ memory: m, kind: 'check', found: at });
  }
  return out;
}

// -- activities -------------------------------------------------------------------------------------

/** The English beside one Mandarin line: text over `span` lines from here, or null where the
 *  line above's English already covers this one. */
export type EnCell = { text: string; span: number } | null;

const HEADING = /^#{1,6}\s/;
interface Block { from: number; to: number }  // line indexes, inclusive

/** Runs of non-blank lines, split at headings too, within lines [from, to). */
function blocks(lines: string[], from: number, to: number): Block[] {
  const out: Block[] = [];
  let start = -1;
  for (let i = from; i <= to; i++) {
    const end = i === to || !lines[i].trim() || (HEADING.test(lines[i]) && start >= 0);
    if (end && start >= 0) { out.push({ from: start, to: i - 1 }); start = -1; }
    if (i < to && lines[i].trim() && start < 0) start = i;
  }
  return out;
}
/** Each section as [first line, end): the preamble, then one per heading. */
function sections(lines: string[]): Array<[number, number]> {
  const starts = [0, ...lines.map((l, i) => (i > 0 && HEADING.test(l) ? i : -1)).filter((i) => i > 0)];
  return starts.map((s, k) => [s, k + 1 < starts.length ? starts[k + 1] : lines.length]);
}

/** The English activity lined up against the Mandarin, one cell per Mandarin line. The
 *  translation is free text, so lines do not correspond; its headings do (they are checked on
 *  return), so sections pair by position. Inside a section, paragraphs pair one to one when
 *  both have the same number; otherwise the whole English section sits beside the Mandarin. */
export function alignActivity(zh: string[], enText: string): EnCell[] {
  const en = enText.replace(/\r\n/g, '\n').split('\n');
  const cells: EnCell[] = zh.map(() => ({ text: '', span: 1 }));
  const text = (b: Block) => en.slice(b.from, b.to + 1).join('\n');
  const place = (from: number, to: number, t: string) => {
    cells[from] = { text: t, span: to - from + 1 };
    for (let i = from + 1; i <= to; i++) cells[i] = null;
  };
  const zs = sections(zh), es = sections(en);
  const n = Math.min(zs.length, es.length);
  for (let k = 0; k < n; k++) {
    // English sections the Mandarin lacks are shown with the last one that pairs.
    const [ef, et] = k === n - 1 ? [es[k][0], en.length] : es[k];
    const zb = blocks(zh, zs[k][0], zs[k][1]), eb = blocks(en, ef, et);
    if (!zb.length) continue;
    if (zb.length === eb.length) zb.forEach((b, i) => place(b.from, b.to, text(eb[i])));
    else place(zb[0].from, zb[zb.length - 1].to, eb.map(text).join('\n\n'));
  }
  return cells;
}
