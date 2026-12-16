// Routing jobs to remote runners: which pool a job lands in, who may claim it, and what
// happens when a runner vanishes. The HTTP hand-off itself (snapshot, presigned URLs, apply)
// is exercised end to end against a real bucket; see deploy/RUNNER.md.
//
// TODO(postgres): needs DATABASE_URL, like jobs.test.ts.
import { mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { App, runnerTakes } from '../src/app.js';
import { LOCAL } from '../src/jobs.js';
import { claimNext, finishJob, reapExpiredLeases } from '../src/dispatch.js';
import { RUNNER_PROTOCOL, runnerCompatible, SERVER_VERSION } from '../src/runner-protocol.js';
import { now } from '../src/util.js';
import { copyExample, REPO } from './harness.js';

const FAKE = [process.execPath, join(import.meta.dirname, 'fake-bcn.mjs')];
let base: string;
let app: App;

async function addRunner(id: string,
  opts: { labels?: string[]; commands?: string[]; seen?: string | null; protocol?: number | null } = {}) {
  await app.db.pool.query(
    'INSERT INTO runners(id, name, token_hash, labels, commands, created, last_seen, protocol) VALUES($1, $1, $2, $3, $4, $5, $6, $7)',
    [id, `hash-${id}`, JSON.stringify(opts.labels ?? []), JSON.stringify(opts.commands ?? []), now(),
      opts.seen === undefined ? now() : opts.seen, opts.protocol === undefined ? RUNNER_PROTOCOL : opts.protocol]);
}

beforeEach(async () => {
  base = realpathSync(mkdtempSync(join(tmpdir(), 'beacon-runners-')));
  copyExample(join(base, 'root'));
  app = await App.create({ root: join(base, 'root'), bcn: FAKE, dataDir: join(base, 'data') });
  await app.db.pool.query('DELETE FROM jobs');
  await app.db.pool.query('DELETE FROM runners');
  await app.db.pool.query('DELETE FROM prefs');  // the database is shared with the other test files
  app.remoteCommands = ['bumpers', 'compose', 'render'];
});

afterEach(async () => {
  await app.stop();
  rmSync(base, { recursive: true, force: true });
});

describe('runnerTakes', () => {
  it('needs the command listed (or none listed) and every required label', () => {
    const r = { commands: '["compose"]', labels: '["heavy","gpu"]' };
    expect(runnerTakes(r, 'compose', [])).toBe(true);
    expect(runnerTakes(r, 'compose', ['heavy'])).toBe(true);
    expect(runnerTakes(r, 'compose', ['heavy', 'arm'])).toBe(false);
    expect(runnerTakes(r, 'bumpers', [])).toBe(false);
    expect(runnerTakes({ commands: '[]', labels: '[]' }, 'bumpers', [])).toBe(true);
  });
});

describe('runnerCompatible', () => {
  it('takes any build on the same protocol, and only the same build from a runner without one', () => {
    expect(runnerCompatible(RUNNER_PROTOCOL, 'some-older-commit')).toBe(true);
    expect(runnerCompatible(RUNNER_PROTOCOL + 1, SERVER_VERSION)).toBe(false);
    expect(runnerCompatible(null, SERVER_VERSION)).toBe(true);
    expect(runnerCompatible(null, 'some-older-commit')).toBe(SERVER_VERSION === 'dev');
  });
});

describe('routing', () => {
  it('auto does not count on a runner that would be refused for its protocol', async () => {
    await addRunner('old', { protocol: RUNNER_PROTOCOL - 1 });
    expect((await app.submitJob('compose', ['KV7015/U01/T01'], {}, 't')).pool).toBe('local');
    await addRunner('current');
    expect((await app.submitJob('compose', ['KV7015/U01/T01'], {}, 't')).pool).toBe('remote');
  });

  it('auto runs locally with no runner online, remotely (one job per topic) once one is', async () => {
    const topics = app.topicsUnder('KV7015/U01');
    expect(topics.length).toBeGreaterThan(1);
    let job = await app.submitJob('compose', ['KV7015/U01'], {}, 't');
    expect(job).toMatchObject({ pool: 'local', targets: ['KV7015/U01'] });

    await addRunner('stale', { seen: '2000-01-01T00:00:00Z' });
    expect((await app.submitJob('compose', ['KV7015/U01'], {}, 't')).pool).toBe('local');

    await addRunner('studio');
    job = await app.submitJob('compose', ['KV7015/U01'], {}, 't');
    expect(job).toMatchObject({ pool: 'remote', targets: [topics[0]] });
    const remote = (await app.jobs.list()).filter((j) => j.pool === 'remote');
    expect(remote.map((j) => j.targets[0]).sort()).toEqual(topics);
  });

  it('only routes commands bcn can carry, and never one set to local', async () => {
    await addRunner('studio');
    await app.db.setPrefs({ routing: { compose: 'local', validate: 'remote' } });
    expect((await app.submitJob('compose', ['KV7015/U01/T01'], {}, 't')).pool).toBe('local');
    expect((await app.submitJob('validate', ['KV7015/U01/T01'], {}, 't')).pool).toBe('local');
  });

  it('remote waits for a runner; required labels must match one for auto', async () => {
    await app.db.setPrefs({ routing: { compose: 'remote', bumpers: 'auto' }, routing_labels: { bumpers: ['heavy'] } });
    expect((await app.submitJob('compose', ['KV7015/U01/T01'], {}, 't')).pool).toBe('remote');
    await addRunner('light');
    expect((await app.submitJob('bumpers', ['KV7015/U01/T01'], {}, 't')).pool).toBe('local');
    await addRunner('big', { labels: ['heavy'] });
    expect((await app.submitJob('bumpers', ['KV7015/U01/T01'], {}, 't')).pool).toBe('remote');
  });
});

describe('claiming', () => {
  const remote = (id: string, accept?: Parameters<typeof claimNext>[1]['accept']) =>
    claimNext(app.db, { pool: 'remote', id, runnerName: id, leaseMs: 30_000, accept });

  it('a pool only claims its own jobs, and a runner only those it takes', async () => {
    const placement = { pool: 'remote' as const, requires: ['heavy'] };
    const r = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'c', 't', placement);
    expect(await claimNext(app.db, { pool: 'local', id: 'worker' })).toBeUndefined();
    expect(await remote('light', (row) => runnerTakes({ commands: '[]', labels: '[]' }, row.command, JSON.parse(row.requires))))
      .toBeUndefined();
    const claimed = await remote('big', (row) => runnerTakes({ commands: '[]', labels: '["heavy"]' }, row.command, JSON.parse(row.requires)));
    expect(claimed).toMatchObject({ id: r.id, state: 'running', runner_id: 'big' });
    expect((await app.jobs.get(r.id))!.runner).toBe('big');
  });

  it('never runs a remote and a local job on the same topic, even claimed at once', async () => {
    const a = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'a', 't', { pool: 'remote', requires: [] });
    const b = await app.jobs.submit('validate', ['KV7015/U01'], {}, 'b', 't');
    const [x, y] = await Promise.all([remote('r1'), claimNext(app.db, { pool: 'local', id: 'w1' })]);
    expect([x?.id, y?.id].filter(Boolean)).toHaveLength(1);
    expect([a.id, b.id]).toContain((x ?? y)!.id);
  });

  it('a runner holds off a topic a local job is waiting for, so an import is not starved', async () => {
    const running = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'a', 't', { pool: 'remote', requires: [] });
    expect((await remote('r1'))?.id).toBe(running.id);
    const next = await app.jobs.submit('compose', ['KV7015/U01/T02'], {}, 'b', 't', { pool: 'remote', requires: [] });
    const elsewhere = await app.jobs.submit('compose', ['KV7016/U01/T01'], {}, 'c', 't', { pool: 'remote', requires: [] });
    const importJob = await app.jobs.submit('transfer', ['KV7015'], {}, 'import', 't');
    expect(await claimNext(app.db, { pool: 'local', id: 'w1' })).toBeUndefined();  // T01 is still running
    expect((await remote('r2'))?.id).toBe(elsewhere.id);  // not KV7015/U01/T02: the import is waiting for KV7015
    expect(await remote('r3')).toBeUndefined();

    const woke = new Promise<void>((resolve) => {
      const off = app.bus.subscribe((ev) => { if (ev.type === 'job-wake') { off(); resolve(); } });
    });
    await finishJob(app.db, app.bus, running.id, { state: 'done', exitCode: 0, durationMs: 1, envelopes: [], log: [] });
    await woke;
    expect((await claimNext(app.db, { pool: 'local', id: 'w1' }))?.id).toBe(importJob.id);
    expect(await remote('r3')).toBeUndefined();  // the import is running on KV7015 now
    await finishJob(app.db, app.bus, importJob.id, { state: 'done', exitCode: 0, durationMs: 1, envelopes: [], log: [] });
    expect((await remote('r3'))?.id).toBe(next.id);
  });

  it('an import holds only the topics it writes, not the unit it runs on', async () => {
    const compose = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'a', 't', { pool: 'remote', requires: [] });
    expect((await remote('r1'))?.id).toBe(compose.id);
    const newTopics = await app.jobs.submit('transfer', ['KV7015/U01'], { import: 'x.zip' }, 'import', 't', LOCAL,
      ['KV7015/U01/T07', 'KV7015/U01/T08']);
    const rewrite = await app.jobs.submit('transfer', ['KV7015/U01'], { import: 'y.zip' }, 'import', 't', LOCAL,
      ['KV7015/U01/T01']);
    expect((await claimNext(app.db, { pool: 'local', id: 'w1' }))?.id).toBe(newTopics.id);  // alongside the compose
    expect(await claimNext(app.db, { pool: 'local', id: 'w1' })).toBeUndefined();  // T01 is being composed
    const t07 = await app.jobs.submit('render', ['KV7015/U01/T07'], {}, 'r', 't');
    expect(await claimNext(app.db, { pool: 'local', id: 'w1' })).toBeUndefined();  // the import is writing T07
    await finishJob(app.db, app.bus, compose.id, { state: 'done', exitCode: 0, durationMs: 1, envelopes: [], log: [] });
    expect((await claimNext(app.db, { pool: 'local', id: 'w1' }))?.id).toBe(rewrite.id);
    expect(t07.id).toBeGreaterThan(0);
  });

  it('exports and check-only imports hold nothing: they never wait, and nothing waits for them', async () => {
    const whole = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'a', 't', { pool: 'remote', requires: [] });
    await remote('r1');
    const blocker = await app.jobs.submit('validate', ['.'], {}, 'v', 't');
    await claimNext(app.db, { pool: 'local', id: 'w1' }).then((r) => expect(r).toBeUndefined());  // '.' waits for the compose
    await app.db.pool.query("UPDATE jobs SET state='cancelled' WHERE id=$1", [blocker.id]);
    const ids: number[] = [];
    for (const [command, args] of [['transfer', { export: true }], ['translation', { export: true }],
      ['transfer', { import: 'x.zip', dry_run: true }], ['intake', { from: 'x.md', dry_run: true }],
      ['translation', { import: 'x.zip', dry_run: true }]] as const) {
      ids.push((await app.jobs.submit(command, ['.'], args, command, 't')).id);
    }
    const claimed: number[] = [];
    for (let row; (row = await claimNext(app.db, { pool: 'local', id: 'w1' }));) claimed.push(row.id);
    expect(claimed).toEqual(ids);  // every one runs at once, beside the compose and each other
    const next = await app.jobs.submit('compose', ['KV7015/U01/T02'], {}, 'b', 't', { pool: 'remote', requires: [] });
    expect((await remote('r2'))?.id).toBe(next.id);
    expect(whole.id).toBeGreaterThan(0);
  });

  it('a lapsed lease interrupts a job that started, and re-queues one that never reported', async () => {
    const started = await app.jobs.submit('compose', ['KV7015/U01/T01'], {}, 'a', 't', { pool: 'remote', requires: [] });
    const silent = await app.jobs.submit('compose', ['KV7015/U01/T02'], {}, 'b', 't', { pool: 'remote', requires: [] });
    await remote('r1');
    await remote('r2');
    const past = '2000-01-01T00:00:00Z';
    await app.db.pool.query('UPDATE jobs SET lease_expires_at=$1', [past]);
    await app.db.pool.query('UPDATE jobs SET last_event=$1 WHERE id=$2', [now(), started.id]);
    await reapExpiredLeases(app.db, app.bus);
    expect((await app.jobs.get(started.id))!.state).toBe('interrupted');
    expect(await app.jobs.get(silent.id)).toMatchObject({ state: 'queued', runner: null, started: null });
  });
});
