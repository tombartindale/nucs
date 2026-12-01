// Starts the backend against a private copy of example/. The contract fixtures were first
// recorded from the Python backend this one replaced, and now pin its behaviour.
//
// Needs a Postgres server at DATABASE_URL (e.g. `docker run -p 5432:5432 -e
// POSTGRES_PASSWORD=postgres postgres:16` and
// `DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres npm test -w server`).
// Each test file gets a fresh database of its own on that server (see fresh-db.ts).
import { spawn, type ChildProcess } from 'node:child_process';
import { cpSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Bcn } from '../src/bcn.js';
import { Bus } from '../src/bus.js';
import { DB } from '../src/db.js';
import { Scheduler } from '../src/scheduler.js';

export const REPO = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
export interface Backend {
  url: string;
  port: number;
  root: string;
  dataDir: string;
  logs: () => string;
  stop: () => Promise<void>;
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => {
      const addr = s.address();
      s.close(() => (addr && typeof addr === 'object' ? resolve(addr.port) : reject(new Error('no port'))));
    });
  });
}

/** Copies the repo's example/ programme to dest, without what running the tooling leaves in
 *  it (build/ outputs, .history/ versions: both git-ignored). Left over from a run against
 *  example/ itself, those would show up in every test as cached results. */
export function copyExample(dest: string, opts: { preserveTimestamps?: boolean } = {}): void {
  const src = join(REPO, 'example');
  cpSync(src, dest, {
    recursive: true, ...opts,
    filter: (from) => !relative(src, from).split(sep).some((p) => p === 'build' || p === '.history' || p === '.DS_Store'),
  });
}

export interface BackendOptions {
  /** Also run a job worker (in this process, as worker.ts would in a deployment), so jobs
   *  submitted through the API actually run. Off by default: the contract suite pins the
   *  API's behaviour without one. */
  worker?: boolean;
}

export async function startBackend(opts: BackendOptions = {}): Promise<Backend> {
  const base = realpathSync(mkdtempSync(join(tmpdir(), 'beacon-contract-')));
  const root = join(base, 'root');
  const dataDir = join(base, 'data');
  // Timestamps are kept so staleness comes out the same in every copy.
  copyExample(root, { preserveTimestamps: true });
  const port = await freePort();
  // --test-disable-auth: the contract suite exercises the API directly, without a browser
  // to hold a session cookie from the magic-link login flow (see server.ts's auth gate).
  const args = ['--root', root, '--port', String(port), '--data-dir', dataDir, '--test-disable-auth'];
  if (!process.env.DATABASE_URL) throw new Error('DATABASE_URL must point at a Postgres server to run these tests; see the top of this file.');
  // A fixed USER: the default operator is the login name, which differs by machine.
  const child: ChildProcess = spawn(process.execPath, ['--import', 'tsx', join(REPO, 'ui', 'server', 'src', 'cli.ts'), ...args],
    { stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, USER: 'tester', BCN: join(REPO, 'tooling', '.venv', 'bin', 'bcn') } });
  let log = '';
  child.stdout?.on('data', (b) => { log += b; });
  child.stderr?.on('data', (b) => { log += b; });
  const url = `http://127.0.0.1:${port}`;
  const stop = async () => {
    if (child.exitCode === null) {
      child.kill('SIGTERM');
      await new Promise((r) => child.once('exit', r));
    }
    rmSync(base, { recursive: true, force: true });
  };
  // Ready when status can be read and the startup queries (doctor, codes) have landed.
  const deadline = Date.now() + 120_000;
  for (;;) {
    if (child.exitCode !== null) throw new Error(`backend exited (${child.exitCode}):\n${log}`);
    try {
      const boot = await (await fetch(`${url}/api/boot`)).json() as { codes: unknown[]; doctor: unknown };
      if (boot.doctor && boot.codes.length && (await fetch(`${url}/api/status`)).ok) break;
    } catch { /* not listening yet */ }
    if (Date.now() > deadline) { await stop(); throw new Error(`backend did not start:\n${log}`); }
    await new Promise((r) => setTimeout(r, 300));
  }
  if (opts.worker) {
    const db = new DB(process.env.DATABASE_URL!);
    await db.init();
    // The database is shared between test files: drop anything another run left queued.
    await db.pool.query("DELETE FROM jobs WHERE state IN ('queued', 'running')");
    const scheduler = new Scheduler(db, new Bus(), new Bcn([join(REPO, 'tooling', '.venv', 'bin', 'bcn')], root), root, () => db.prefs());
    scheduler.start();
    const stopBackend = stop;
    return { url, port, root, dataDir, logs: () => log, stop: async () => { await scheduler.stop(); await db.close(); await stopBackend(); } };
  }
  return { url, port, root, dataDir, logs: () => log, stop };
}

// -- normalising responses so two backends (and two runs) can be compared -------------------------
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$/;
const VOLATILE_NUMBERS = new Set(['duration_ms', 'elapsed_ms', 'eta_ms', 'last_event_age_ms', 'version', 'status_version', '_status_version']);

export function normalise(value: unknown, b: Backend): unknown {
  const text = (s: string) => {
    let out = s.split(b.root).join('<ROOT>').split(b.dataDir).join('<DATA>');
    if (ISO.test(out)) out = '<TIME>';
    // Intake and edit pastes are named by the clock.
    out = out.replace(/\d{8}-\d{6}-\d{6}\.md/g, '<STAMP>.md');
    return out;
  };
  const walk = (v: unknown, key?: string): unknown => {
    if (typeof v === 'string') return text(v);
    if (typeof v === 'number' && key && VOLATILE_NUMBERS.has(key)) return '<N>';
    if (Array.isArray(v)) return v.map((x) => walk(x));
    if (v && typeof v === 'object') {
      const out: Record<string, unknown> = {};
      for (const k of Object.keys(v).sort()) out[k] = walk((v as Record<string, unknown>)[k], k);
      return out;
    }
    return v;
  };
  return walk(value);
}
