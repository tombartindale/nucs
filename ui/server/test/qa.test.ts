// Pure: a synthetic bcn status plus review rows into buildQaItems. No DB, no bcn.
import { describe, expect, it } from 'vitest';
import type { StatusArtifact, StatusEnvelope, TopicStatus } from '@beacon/shared';
import type { QaCommentRow, QaReviewRow } from '../src/db.js';
import { buildQaItems, QA_ITEM, toQaComment } from '../src/qa.js';

function art(key: string, kind: string, lang: 'en' | 'zh', exists: boolean, extra: Partial<StatusArtifact> = {}): StatusArtifact {
  return { key, path: `KV7015/U01/T01/${key}`, lang, kind, exists, bytes: 1, mtime: '2026-11-01T10:00:00Z', hydration: 'local', stale: false, ...extra };
}

function topic(id: string, artifacts: StatusArtifact[]): TopicStatus {
  const [module, unit] = id.split('-');
  return { topic: id, module, unit, title: `Title ${id}`, path: id.split('-').join('/'), artifacts } as unknown as TopicStatus;
}

function env(results: TopicStatus[], documents: Array<{ path: string; exists: boolean }> = []): StatusEnvelope {
  return {
    results,
    summary: { modules: { KV7015: { documents, unit_titles: { U01: 'Questions', U02: 'Answers' } } } },
  } as unknown as StatusEnvelope;
}

const VIDEO = (exists = true, extra: Partial<StatusArtifact> = {}) => art('build/composed.zh.mp4', 'composed', 'zh', exists, extra);
const noFiles = { mtime: () => null, exists: () => false, json: () => null };

function review(item: string, extra: Partial<QaReviewRow> = {}): Map<string, QaReviewRow> {
  return new Map([[item, {
    item, status: 'to_review', status_by: '', status_at: null, reviewed_mtime: null,
    comments: 0, open_comments: 0, last_comment: null, ...extra,
  }]]);
}

describe('buildQaItems', () => {
  it('lists a topic once its composed Mandarin video exists', () => {
    const items = buildQaItems(env([
      topic('KV7015-U01-T01', [VIDEO(), art('build/composed.mp4', 'composed', 'en', true)]),
      topic('KV7015-U01-T02', [VIDEO(false)]),
    ]), new Map(), noFiles);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      item: 'video:KV7015-U01-T01', type: 'video', topic: 'KV7015-U01-T01', unit: 'U01', title: 'Title KV7015-U01-T01',
      path: 'KV7015/U01/T01/build/composed.zh.mp4',
      status: 'to_review', comments: 0, changedSinceReview: false,
    });
  });

  it('reads both languages\' subtitles as compose took them, with the Mandarin intro\'s length', () => {
    const dir = 'KV7015/U01/T01/';
    const fake = (present: string[], compose: unknown = null) => ({
      mtime: () => null, exists: (p: string) => present.includes(p),
      json: (p: string) => (p === `${dir}build/compose.zh.json` ? compose : null),
    });
    const built = [`${dir}build/subtitles/KV7015-U01-T01.zh.srt`, `${dir}build/subtitles/KV7015-U01-T01.en.srt`,
      `${dir}edit/master.zh.srt`, `${dir}edit/master.srt`];
    const a = buildQaItems(env([topic('KV7015-U01-T01', [VIDEO()])]), new Map(), fake(built, { results: [{ body_offset: 4.2 }] }))[0];
    expect(a).toMatchObject({ srt: built[0], srtEn: built[1], srtOffset: 4.2 });
    const b = buildQaItems(env([topic('KV7015-U01-T01', [VIDEO()])]), new Map(), fake(built.slice(2)))[0];
    expect(b).toMatchObject({ srt: built[2], srtEn: built[3], srtOffset: 0 });
    expect(buildQaItems(env([topic('KV7015-U01-T01', [VIDEO()])]), new Map(), fake([]))[0]).toMatchObject({ srt: null, srtEn: null });
  });

  it('ignores the English composed video and alternative layouts', () => {
    const items = buildQaItems(env([topic('KV7015-U01-T01', [
      art('build/composed.mp4', 'composed', 'en', true), art('build/composed.zh.portrait.mp4', 'composed', 'zh', true),
    ])]), new Map(), noFiles);
    expect(items).toEqual([]);
  });

  it('lists each unit whose Mandarin activity exists, titled by the unit', () => {
    const items = buildQaItems(env([], [
      { path: 'KV7015/U01/activity.md', exists: true },
      { path: 'KV7015/U01/activity.zh.md', exists: true },
      { path: 'KV7015/U02/activity.zh.md', exists: false },
      { path: 'KV7015/assignment-1.zh.md', exists: true },
    ]), new Map(), { ...noFiles, mtime: (p) => (p === 'KV7015/U01/activity.zh.md' ? '2026-11-02T00:00:00.000Z' : null),
      exists: (p) => p === 'KV7015/U01/activity.md' });
    expect(items.map((i) => i.type)).toEqual(['brief', 'activity']);  // the brief: see 'module documents in QA'
    expect(items[1]).toMatchObject({
      item: 'activity:KV7015/U01', type: 'activity', topic: null, title: 'Questions',
      path: 'KV7015/U01/activity.zh.md', pathEn: 'KV7015/U01/activity.md', mtime: '2026-11-02T00:00:00.000Z',
    });
    expect(QA_ITEM.test(items[1].item)).toBe(true);
  });

  it('orders by unit, topics before the unit activity', () => {
    const items = buildQaItems(env([topic('KV7015-U01-T02', [VIDEO()]), topic('KV7015-U01-T01', [VIDEO()])],
      [{ path: 'KV7015/U01/activity.zh.md', exists: true }]), new Map(), noFiles);
    expect(items.map((i) => i.item)).toEqual(['video:KV7015-U01-T01', 'video:KV7015-U01-T02', 'activity:KV7015/U01']);
  });

  it('merges the verdict and comment counts, and the latest activity', () => {
    const items = buildQaItems(env([topic('KV7015-U01-T01', [VIDEO()])]), review('video:KV7015-U01-T01', {
      status: 'approved', status_by: 'a@x.org', status_at: '2026-11-03T00:00:00Z', reviewed_mtime: '2026-11-01T10:00:00Z',
      comments: 3, open_comments: 1, last_comment: '2026-11-04T00:00:00Z',
    }), noFiles);
    expect(items[0]).toMatchObject({
      status: 'approved', statusBy: 'a@x.org', comments: 3, openComments: 1,
      lastActivity: '2026-11-04T00:00:00Z', changedSinceReview: false,
    });
  });

  it('flags a file that changed after its verdict, but not one still to review', () => {
    const later = VIDEO(true, { mtime: '2026-11-05T00:00:00Z' });
    const approved = buildQaItems(env([topic('KV7015-U01-T01', [later])]),
      review('video:KV7015-U01-T01', { status: 'approved', reviewed_mtime: '2026-11-01T10:00:00Z' }), noFiles);
    expect(approved[0].changedSinceReview).toBe(true);
    const pending = buildQaItems(env([topic('KV7015-U01-T01', [later])]),
      review('video:KV7015-U01-T01', { status: 'to_review', reviewed_mtime: '2026-11-01T10:00:00Z' }), noFiles);
    expect(pending[0].changedSinceReview).toBe(false);
  });

  it('treats an unknown stored status as to_review', () => {
    const items = buildQaItems(env([topic('KV7015-U01-T01', [VIDEO()])]), review('video:KV7015-U01-T01', { status: 'bogus' }), noFiles);
    expect(items[0].status).toBe('to_review');
  });
});

describe('toQaComment', () => {
  const row: QaCommentRow = {
    id: 1, item: 'video:KV7015-U01-T01', body: 'Tone is off', kind: 'suggestion', anchor_t: 12.5, anchor_line: null,
    by: 'Reviewer@x.org', at: '2026-11-01T00:00:00Z', resolved: false, resolved_by: null, resolved_at: null, via: null, original: null, item_mtime: null,
  };
  it('marks the signed-in author\'s own comments, ignoring case', () => {
    expect(toQaComment(row, 'reviewer@x.org')).toMatchObject({ mine: true, kind: 'suggestion', anchorT: 12.5 });
    expect(toQaComment(row, 'other@x.org').mine).toBe(false);
    expect(toQaComment(row, null).mine).toBe(false);
  });
  it('carries where a comment came from', () => {
    expect(toQaComment(row, null).via).toBeNull();
    expect(toQaComment({ ...row, via: 'claude' }, null).via).toBe('claude');
  });
  it('carries the wording a suggestion replaces', () => {
    expect(toQaComment(row, null).original).toBeNull();
    expect(toQaComment({ ...row, original: '课题' }, null).original).toBe('课题');
  });
  it('marks a comment written before the file last changed as about an earlier version', () => {
    const at = { ...row, item_mtime: '2026-11-01T10:00:00Z' };
    expect(toQaComment(at, null, '2026-11-01T10:00:00.000Z').earlierVersion).toBe(false);
    expect(toQaComment(at, null, '2026-11-02T09:00:00.000Z').earlierVersion).toBe(true);
    expect(toQaComment(at, null, null).earlierVersion).toBe(false);
    // Comments saved before item_mtime existed fall back to when they were written.
    expect(toQaComment(row, null, '2026-10-31T00:00:00Z').earlierVersion).toBe(false);
    expect(toQaComment(row, null, '2026-11-03T00:00:00Z').earlierVersion).toBe(true);
  });
});

describe('QA_ITEM', () => {
  it('accepts only video and activity keys', () => {
    expect(QA_ITEM.test('video:KV7015-U01-T01')).toBe(true);
    expect(QA_ITEM.test('activity:KV7015/U01')).toBe(true);
    expect(QA_ITEM.test('activity:KV7015/U01/../x')).toBe(false);
    expect(QA_ITEM.test('video:../etc')).toBe(false);
  });

  it('accepts assignment brief and additional document keys', () => {
    expect(QA_ITEM.test('brief:KV7015/assignment-2')).toBe(true);
    expect(QA_ITEM.test('extra:KV7015/extra-case-study')).toBe(true);
    expect(QA_ITEM.test('extra:KV7015/U01/extra-notes')).toBe(true);
    expect(QA_ITEM.test('extra:KV7015/U01/../extra-x')).toBe(false);
    expect(QA_ITEM.test('brief:KV7015/assignment-1.zh')).toBe(false);
  });
});

describe('module documents in QA', () => {
  const docEnv = (documents: Array<Record<string, unknown>>, extras: Array<Record<string, unknown>> = []) => ({
    results: [], summary: { modules: { KV7015: { documents, extras, unit_titles: { U01: 'Questions' } } } },
  } as unknown as StatusEnvelope);
  const files = (mtimes: Record<string, string>) => ({
    mtime: (p: string) => mtimes[p] ?? null, exists: (p: string) => p in mtimes, json: () => null,
  });

  it('lists translated briefs and additional documents beside their English, module-level ones first', () => {
    const items = buildQaItems(docEnv([
      { path: 'KV7015/assignment-1.md', exists: true },
      { path: 'KV7015/assignment-1.zh.md', exists: true, translation_stale: false },
      { path: 'KV7015/assignment-2.md', exists: true },
      { path: 'KV7015/U01/activity.zh.md', exists: true },
    ], [
      { path: 'KV7015/U01/extra-notes.md', translated: true, stale: null },
      { path: 'KV7015/extra-case.md', translated: false, stale: null },
    ]), new Map(), files({ 'KV7015/assignment-1.md': 'x', 'KV7015/U01/activity.md': 'x' }));
    expect(items.map((i) => i.item)).toEqual(['brief:KV7015/assignment-1', 'activity:KV7015/U01', 'extra:KV7015/U01/extra-notes']);
    expect(items[0]).toMatchObject({ type: 'brief', unit: null, title: 'Assignment 1', path: 'KV7015/assignment-1.zh.md',
      pathEn: 'KV7015/assignment-1.md', englishChanged: false });
    expect(items[2]).toMatchObject({ type: 'extra', unit: 'U01', title: 'extra-notes', path: 'KV7015/U01/extra-notes.zh.md',
      pathEn: 'KV7015/U01/extra-notes.md' });
    for (const i of items) expect(QA_ITEM.test(i.item)).toBe(true);
  });

  it('flags English changed since translation, and reopens a verdict given before that edit', () => {
    const docs = [{ path: 'KV7015/U01/activity.zh.md', exists: true, translation_stale: true }];
    const f = files({ 'KV7015/U01/activity.zh.md': '2026-11-01T00:00:00Z', 'KV7015/U01/activity.md': '2026-11-10T00:00:00Z' });
    const verdict = (status_at: string) => review('activity:KV7015/U01',
      { status: 'approved', status_at, reviewed_mtime: '2026-11-01T00:00:00Z' });
    const before = buildQaItems(docEnv(docs), verdict('2026-11-05T00:00:00Z'), f)[0];
    expect(before).toMatchObject({ englishChanged: true, changedSinceReview: true });
    // Approved again, knowing the English moved on: settled, though the note stays.
    const after = buildQaItems(docEnv(docs), verdict('2026-11-12T00:00:00Z'), f)[0];
    expect(after).toMatchObject({ englishChanged: true, changedSinceReview: false });
    // An English edit that doesn't change what was translated (translation_stale false) never reopens it.
    const fresh = buildQaItems(docEnv([{ ...docs[0], translation_stale: false }]), verdict('2026-11-05T00:00:00Z'), f)[0];
    expect(fresh).toMatchObject({ englishChanged: false, changedSinceReview: false });
  });
});
