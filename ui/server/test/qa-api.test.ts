// The Mandarin QA routes end to end: a real backend over a copy of example/, given a
// composed Mandarin video and a Mandarin activity, then a verdict and comment round trip.
// Needs DATABASE_URL like the contract suite (see harness.ts).
import { copyFileSync, mkdirSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { QaItemResponse, QaListResponse, QaMemoryResponse } from '@beacon/shared';
import { startBackend, type Backend } from './harness.js';

const VIDEO = 'video:KV7015-U01-T01';
const ACTIVITY = 'activity:KV7015/U01';

let b: Backend;
beforeAll(async () => {
  b = await startBackend();
  mkdirSync(join(b.root, 'KV7015/U01/T01/build'), { recursive: true });
  writeFileSync(join(b.root, 'KV7015/U01/T01/build/composed.zh.mp4'), 'not really a video');
  copyFileSync(join(b.root, 'KV7015/U01/activity.md'), join(b.root, 'KV7015/U01/activity.zh.md'));
  await fetch(`${b.url}/api/status/refresh`, { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' } });
  // The database is shared between runs: start each item from a clean slate.
  for (const item of [VIDEO, ACTIVITY]) {
    const r = await get<QaItemResponse>(item);
    for (const c of r.comments) await send(`/api/qa/comments/${c.id}`, 'DELETE');
    await send(`${path(item)}/status`, 'PUT', { status: 'to_review' });
  }
  for (const m of (await send<QaMemoryResponse>('/api/qa/memory', 'GET')).body.memory) await send(`/api/qa/memory/${m.id}`, 'DELETE');
}, 180_000);
afterAll(async () => { await b?.stop(); });

const path = (item: string) => `/api/qa/item/${encodeURIComponent(item)}`;
async function send<T = QaItemResponse>(url: string, method: string, body?: unknown): Promise<{ status: number; body: T }> {
  const r = await fetch(b.url + url, { method, body: body === undefined ? undefined : JSON.stringify(body),
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' } });
  return { status: r.status, body: await r.json() as T };
}
async function get<T>(item: string): Promise<T> { return (await send<T>(path(item), 'GET')).body; }

describe('QA API', () => {
  it('lists the composed Mandarin video and the Mandarin activity', async () => {
    const { body } = await send<QaListResponse>('/api/qa', 'GET');
    const keys = body.items.map((i) => i.item);
    expect(keys).toContain(VIDEO);
    expect(keys).toContain(ACTIVITY);
    expect(keys).not.toContain('video:KV7015-U01-T02');
    const act = body.items.find((i) => i.item === ACTIVITY)!;
    expect(act).toMatchObject({ type: 'activity', path: 'KV7015/U01/activity.zh.md', pathEn: 'KV7015/U01/activity.md', status: 'to_review' });
  });

  it('takes anchored comments, resolves and deletes them', async () => {
    const added = await send(`${path(ACTIVITY)}/comments`, 'POST', { body: 'Heading not translated', kind: 'suggestion', anchorLine: 3 });
    expect(added.status).toBe(200);
    expect(added.body.comments).toHaveLength(1);
    const c = added.body.comments[0];
    expect(c).toMatchObject({ body: 'Heading not translated', kind: 'suggestion', anchorLine: 3, anchorT: null, resolved: false });

    const resolved = await send(`/api/qa/comments/${c.id}`, 'PATCH', { resolved: true });
    expect(resolved.body.comments[0].resolved).toBe(true);
    expect(resolved.body.item).toMatchObject({ comments: 1, openComments: 0 });

    const deleted = await send(`/api/qa/comments/${c.id}`, 'DELETE');
    expect(deleted.body.comments).toEqual([]);
  });

  it('keeps the wording a selected-text suggestion replaces', async () => {
    const added = await send(`${path(VIDEO)}/comments`, 'POST', { body: '研究课题', kind: 'suggestion', anchorT: 1.2, original: ' 题目 ' });
    expect(added.status).toBe(200);
    const c = added.body.comments.find((x) => x.body === '研究课题')!;
    expect(c).toMatchObject({ original: '题目', kind: 'suggestion', anchorT: 1.2 });
    expect((await send(`${path(VIDEO)}/comments`, 'POST', { body: 'x', kind: 'comment', original: '题目' })).status).toBe(400);
    expect((await send(`${path(VIDEO)}/comments`, 'POST', { body: 'x', kind: 'suggestion', original: '字'.repeat(1001) })).status).toBe(400);
    await send(`/api/qa/comments/${c.id}`, 'DELETE');
  });

  it('remembers agreed changes for every item, and forgets them', async () => {
    const r = await send<QaMemoryResponse>('/api/qa/memory', 'POST',
      { original: '题目', replacement: '课题', context: 'Every research project begins with a topic', item: VIDEO, commentId: 7 });
    expect(r.status).toBe(200);
    expect(r.body.memory).toHaveLength(1);
    const m = r.body.memory[0];
    expect(m).toMatchObject({ original: '题目', replacement: '课题', item: VIDEO, commentId: 7 });
    expect(m.by).toBeTruthy();
    // Remembering the same change again adds nothing.
    expect((await send<QaMemoryResponse>('/api/qa/memory', 'POST', { original: '题目', replacement: '课题' })).body.memory).toHaveLength(1);
    // Shared: the other item's screen sees it too.
    expect((await get<QaItemResponse>(ACTIVITY)).memory.map((x) => x.id)).toContain(m.id);
    expect((await send('/api/qa/memory', 'POST', { original: '题目', replacement: '' })).status).toBe(400);
    expect((await send('/api/qa/memory', 'POST', { original: '题目', replacement: '题目' })).status).toBe(400);
    expect((await send('/api/qa/memory', 'POST', { original: 'a', replacement: 'b', item: '../x' })).status).toBe(400);
    const gone = await send<QaMemoryResponse>(`/api/qa/memory/${m.id}`, 'DELETE');
    expect(gone.body.memory).toEqual([]);
    expect((await send(`/api/qa/memory/${m.id}`, 'DELETE')).status).toBe(404);
  });

  it('serves subtitles shifted onto the composed video\'s timeline', async () => {
    const vtt = async (q: string) => (await fetch(`${b.url}/files/KV7015/U01/T01/edit/master.srt?format=vtt${q}`)).text();
    expect(await vtt('')).toContain('00:00:00.600 --> 00:00:03.457');
    expect(await vtt('&offset=4.25')).toContain('00:00:04.850 --> 00:00:07.707');
    expect((await fetch(`${b.url}/files/KV7015/U01/T01/edit/master.srt?format=vtt&offset=-1`)).status).toBe(400);
    const { body } = await send<QaListResponse>('/api/qa', 'GET');
    expect(body.items.find((i) => i.item === VIDEO)).toMatchObject({ srtEn: 'KV7015/U01/T01/edit/master.srt', srtOffset: 0 });
  });

  it('records a verdict and flags the file changing after it', async () => {
    const approved = await send(`${path(VIDEO)}/status`, 'PUT', { status: 'approved' });
    expect(approved.body.item).toMatchObject({ status: 'approved', changedSinceReview: false });
    expect(approved.body.item.statusAt).toBeTruthy();

    const later = new Date(Date.now() + 60_000);
    utimesSync(join(b.root, 'KV7015/U01/activity.zh.md'), later, later);
    await send(`${path(ACTIVITY)}/status`, 'PUT', { status: 'changes_needed' });
    const future = new Date(Date.now() + 120_000);
    utimesSync(join(b.root, 'KV7015/U01/activity.zh.md'), future, future);
    expect((await get<QaItemResponse>(ACTIVITY)).item.changedSinceReview).toBe(true);
  });

  it('marks comments written before the video was composed again as about an earlier version', async () => {
    const added = await send(`${path(VIDEO)}/comments`, 'POST', { body: 'Subtitle late', anchorT: 3 });
    const c = added.body.comments[added.body.comments.length - 1];
    expect(c.earlierVersion).toBe(false);
    const recomposed = new Date(Date.now() + 180_000);
    utimesSync(join(b.root, 'KV7015/U01/T01/build/composed.zh.mp4'), recomposed, recomposed);
    await fetch(`${b.url}/api/status/refresh`, { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' } });
    const after = await get<QaItemResponse>(VIDEO);
    expect(after.comments.find((x) => x.id === c.id)).toMatchObject({ earlierVersion: true, body: 'Subtitle late', resolved: false });
    const fresh = await send(`${path(VIDEO)}/comments`, 'POST', { body: 'Still late' });
    expect(fresh.body.comments[fresh.body.comments.length - 1].earlierVersion).toBe(false);
    for (const x of fresh.body.comments) await send(`/api/qa/comments/${x.id}`, 'DELETE');
  });

  it('refuses bad input', async () => {
    expect((await send(`${path(VIDEO)}/status`, 'PUT', { status: 'done' })).status).toBe(400);
    expect((await send(`${path(VIDEO)}/comments`, 'POST', { body: '   ' })).status).toBe(400);
    expect((await send(`${path(VIDEO)}/comments`, 'POST', { body: 'x', anchorT: -1 })).status).toBe(400);
    expect((await send(path('video:KV7015-U01-T02'), 'GET')).status).toBe(400);  // no Mandarin video yet
    expect((await send(path('activity:../../etc'), 'GET')).status).toBe(400);
    expect((await send('/api/qa/comments/999999', 'PATCH', { resolved: true })).status).toBe(404);
  });
});
