// Mandarin QA: which deliverables are ready for an internal review, and where each stands.
//
// Pure: bcn status in, plus the review rows from the UI database, QA items out. Nothing
// here decides pipeline state. An item is "ready for QA" simply because its Mandarin file
// exists: a topic's composed Mandarin video, or the Mandarin of a module document that goes to
// the translator (a unit's activity, an assignment brief, an additional document).
import type { QaComment, QaCommentKind, QaItem, QaMemory, QaStatus, StatusEnvelope } from '@beacon/shared';
import type { QaCommentRow, QaMemoryRow, QaReviewRow } from './db.js';

export const QA_STATUSES: readonly QaStatus[] = ['to_review', 'changes_needed', 'approved'];
export const QA_KINDS: readonly QaCommentKind[] = ['comment', 'suggestion'];
export const QA_ITEM = /^(video:[A-Z]{2}\d{4}-U\d{2}-T\d{2}|activity:[A-Z]{2}\d{4}\/U\d{2}|brief:[A-Z]{2}\d{4}\/assignment-\d+|extra:[A-Z]{2}\d{4}\/(U\d{2}\/)?extra-[A-Za-z0-9_-]+)$/;
export const QA_COMMENT_MAX = 5_000;
/** Longest selected wording a suggestion or remembered change may carry. */
export const QA_ORIGINAL_MAX = 1_000;

const ACTIVITY_ZH = /^([A-Z]{2}\d{4})\/(U\d{2})\/activity\.zh\.md$/;
const BRIEF_ZH = /^([A-Z]{2}\d{4})\/assignment-(\d+)\.zh\.md$/;
const EXTRA = /^([A-Z]{2}\d{4})\/(?:(U\d{2})\/)?(extra-[A-Za-z0-9_-]+)\.md$/;
const VIDEO_KEY = 'build/composed.zh.mp4';

/** The files QA needs, before any review state is merged in. */
type Candidate = Omit<QaItem, 'status' | 'statusBy' | 'statusAt' | 'changedSinceReview' | 'openComments' | 'comments' | 'lastActivity'>;

/** What QA reads off the disk beyond bcn status: a file's mtime, whether it exists, a JSON file. */
export interface QaFiles {
  mtime: (path: string) => string | null;
  exists: (path: string) => boolean;
  json: (path: string) => unknown;
}

/** Seconds the composed video's body starts after its own start: the intro bumper's length,
 *  as compose recorded it. 0 when compose has not said (no intro, or no result to read). */
function bodyOffset(result: unknown): number {
  const r = (result as { results?: Array<{ body_offset?: unknown }> } | null)?.results?.[0]?.body_offset;
  return typeof r === 'number' && Number.isFinite(r) && r > 0 ? r : 0;
}

function candidates(env: StatusEnvelope, files: QaFiles): Candidate[] {
  const out: Candidate[] = [];
  for (const t of env.results) {
    const video = t.artifacts.find((a) => a.key === VIDEO_KEY);
    if (!video?.exists) continue;
    // The subtitles exactly as compose took them (the built subtitle file, else the edit's
    // master), in both languages, on the body's own timeline. The page shifts both by the
    // Mandarin video's intro so they line up with what plays. The delivered sidecar is not
    // used: it is only written by a full compose and English and Mandarin are shifted by
    // their own intros, so it can be missing, unshifted or on the wrong timeline here.
    const dir = video.path.slice(0, -VIDEO_KEY.length);
    const first = (...paths: string[]) => paths.find((p) => files.exists(p)) ?? null;
    out.push({
      item: `video:${t.topic}`, type: 'video', module: t.module, unit: t.unit, topic: t.topic, title: t.title,
      path: video.path,
      srt: first(`${dir}build/subtitles/${t.topic}.zh.srt`, `${dir}edit/master.zh.srt`),
      srtEn: first(`${dir}build/subtitles/${t.topic}.en.srt`, `${dir}edit/master.srt`),
      srtOffset: bodyOffset(files.json(`${dir}build/compose.zh.json`)),
      pathEn: null,
      mtime: video.mtime, stale: video.stale === true, englishChanged: false,
    });
  }
  for (const [module, summary] of Object.entries(env.summary.modules)) {
    for (const d of summary.documents) {
      const m = ACTIVITY_ZH.exec(d.path);
      if (!m || !d.exists || m[1] !== module) continue;
      const unit = m[2];
      out.push({
        item: `activity:${module}/${unit}`, type: 'activity', module, unit, topic: null,
        title: summary.unit_titles[unit] || unit, path: d.path, srt: null, srtEn: null, srtOffset: 0,
        pathEn: files.exists(`${module}/${unit}/activity.md`) ? `${module}/${unit}/activity.md` : null,
        mtime: files.mtime(d.path), stale: false, englishChanged: d.translation_stale === true,
      });
    }
    for (const d of summary.documents) {
      const m = BRIEF_ZH.exec(d.path);
      if (!m || !d.exists || m[1] !== module) continue;
      const en = `${module}/assignment-${m[2]}.md`;
      out.push({
        item: `brief:${module}/assignment-${m[2]}`, type: 'brief', module, unit: null, topic: null,
        title: `Assignment ${m[2]}`, path: d.path, srt: null, srtEn: null, srtOffset: 0,
        pathEn: files.exists(en) ? en : null,
        mtime: files.mtime(d.path), stale: false, englishChanged: d.translation_stale === true,
      });
    }
    for (const x of summary.extras ?? []) {
      const m = EXTRA.exec(x.path);
      if (!m || !x.translated || m[1] !== module) continue;
      const zh = x.path.replace(/\.md$/, '.zh.md');
      out.push({
        item: `extra:${x.path.replace(/\.md$/, '')}`, type: 'extra', module, unit: m[2] ?? null, topic: null,
        title: m[3], path: zh, srt: null, srtEn: null, srtOffset: 0, pathEn: x.path,
        mtime: files.mtime(zh), stale: false, englishChanged: x.stale === true,
      });
    }
  }
  return out;
}

/** Every item ready for QA, with its verdict and comment counts, in programme order. */
export function buildQaItems(env: StatusEnvelope, reviews: Map<string, QaReviewRow>, files: QaFiles): QaItem[] {
  const items = candidates(env, files).map((c): QaItem => {
    const r = reviews.get(c.item);
    const status = (r && (QA_STATUSES as string[]).includes(r.status) ? r.status : 'to_review') as QaStatus;
    // Changed since the verdict: the Mandarin itself, or (for a document) the English it was
    // translated from, edited after the verdict. A new verdict, given knowing the English moved
    // on, settles it: the reviewer may judge the change doesn't touch the Mandarin.
    const enMtime = c.englishChanged && c.pathEn ? files.mtime(c.pathEn) : null;
    const changed = status !== 'to_review' && (
      (!!c.mtime && !!r?.reviewed_mtime && c.mtime > r.reviewed_mtime)
      || (!!enMtime && !!r?.status_at && enMtime > r.status_at));
    const last = [r?.status_at ?? null, r?.last_comment ?? null].filter((x): x is string => !!x).sort().pop() ?? null;
    return {
      ...c, status, statusBy: r?.status_by ?? '', statusAt: r?.status_at ?? null,
      changedSinceReview: changed, openComments: r?.open_comments ?? 0, comments: r?.comments ?? 0, lastActivity: last,
    };
  });
  // By module (its own briefs and documents first), then unit: its videos, then its documents.
  const key = (i: QaItem) => `${i.module}/${i.unit ?? ''}/${i.topic ?? `~${i.type === 'activity' ? '' : i.title}`}`;
  return items.sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0));
}

/** A comment is about an earlier version when the item's file has changed since it was written
 *  (re-composed, or the document edited): judged by the file's mtime saved with the comment,
 *  else, for comments from before that was saved, by when the comment was written. */
function earlierVersion(r: QaCommentRow, mtime: string | null): boolean {
  const now = mtime ? Date.parse(mtime) : NaN;
  const then = Date.parse(r.item_mtime ?? r.at);
  return Number.isFinite(now) && Number.isFinite(then) && now > then;
}

export function toQaComment(r: QaCommentRow, me: string | null, mtime: string | null = null): QaComment {
  return {
    id: r.id, item: r.item, body: r.body, kind: (r.kind === 'suggestion' ? 'suggestion' : 'comment'),
    anchorT: r.anchor_t, anchorLine: r.anchor_line, by: r.by, at: r.at,
    resolved: r.resolved, resolvedBy: r.resolved_by, resolvedAt: r.resolved_at,
    mine: !!me && r.by.toLowerCase() === me.toLowerCase(),
    via: r.via === 'claude' ? 'claude' : null,
    original: r.original ?? null,
    earlierVersion: earlierVersion(r, mtime),
  };
}

export function toQaMemory(r: QaMemoryRow): QaMemory {
  return { id: r.id, original: r.original, replacement: r.replacement, context: r.context,
    item: r.item, commentId: r.comment_id, by: r.by, at: r.at };
}
