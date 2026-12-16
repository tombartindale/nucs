// The UI's own small Postgres database: job history and preferences, nothing else.
//
// Pipeline state never goes in here. Losing this database loses job history and
// preferences; every topic still looks exactly as done as it is. Connects via
// DATABASE_URL (a standard Postgres connection string), so the UI can run as one of
// several services in a multi-user Docker Compose stack instead of a single-user
// desktop app with a local file.
import { randomBytes } from 'node:crypto';
import { Pool } from 'pg';
import type { Prefs } from '@beacon/shared';
import { now } from './util.js';

const SCHEMA = `
CREATE TABLE IF NOT EXISTS jobs (
    id SERIAL PRIMARY KEY,
    created TEXT NOT NULL,
    started TEXT,
    finished TEXT,
    by TEXT,
    command TEXT NOT NULL,
    label TEXT NOT NULL,
    targets TEXT NOT NULL,      -- JSON list of paths relative to the root
    args TEXT NOT NULL,         -- JSON object
    state TEXT NOT NULL,        -- queued | running | done | failed | cancelled | interrupted
    exit_code INTEGER,
    duration_ms INTEGER,
    envelope TEXT,              -- JSON: the envelope(s) exactly as bcn printed them
    log TEXT,                   -- the tail of stderr, NDJSON lines as received
    -- The rest exist so any API replica can read a running job's live state, since the
    -- worker actually running it may be a different process (even a different host).
    target_index INTEGER NOT NULL DEFAULT 0,
    progress TEXT,              -- JSON: the most recent 'progress' event from bcn's stderr
    last_event TEXT,            -- when progress/log was last observed; used for stall detection
    cancel_requested BOOLEAN NOT NULL DEFAULT false,
    worker_id TEXT              -- which worker process is running this job, for diagnostics
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
-- Remote runners (runner-api.ts). Added after the table first shipped, hence ALTER ... IF NOT
-- EXISTS: this file is the only migration mechanism, and every statement in it must stay
-- safe to run again on every start.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS pool TEXT NOT NULL DEFAULT 'local';   -- local | remote
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS requires TEXT NOT NULL DEFAULT '[]';  -- JSON: labels a runner must have
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS runner_id TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS runner_name TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lease_expires_at TEXT;               -- a remote job not reported on by then is interrupted
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS snapshot_stamp DOUBLE PRECISION;     -- bcn bundle create's stamp, for apply
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS locks TEXT;                          -- JSON: what it holds in the queue; NULL = its targets
CREATE TABLE IF NOT EXISTS runners (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,  -- sha256 of the bearer token; the token itself is never stored
    labels TEXT NOT NULL DEFAULT '[]',    -- JSON list
    commands TEXT NOT NULL DEFAULT '[]',  -- JSON list; empty takes any command routed to runners
    slots INTEGER NOT NULL DEFAULT 1,
    version TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    last_seen TEXT,
    revoked BOOLEAN NOT NULL DEFAULT false
);
ALTER TABLE runners ADD COLUMN IF NOT EXISTS protocol INTEGER;  -- runner-protocol.ts; NULL: a runner from before protocols
-- One-time tokens an administrator hands to a new runner so it can register itself.
CREATE TABLE IF NOT EXISTS runner_registration_tokens (
    token_hash TEXT PRIMARY KEY,
    created TEXT NOT NULL,
    expires TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS prefs (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- One row per live worker process, refreshed on a short interval. A 'running' job whose
-- worker has no recent heartbeat was abandoned by a crashed/killed worker and is marked
-- interrupted, the same way a restarted single-process backend used to recover its own
-- crashed jobs.
CREATE TABLE IF NOT EXISTS worker_heartbeats (worker_id TEXT PRIMARY KEY, last_seen TEXT NOT NULL);
-- A module's owner and ICS feed token. delivery_date is unused as of the per-unit
-- scheduling change (see unit_plans below) but stays in the schema since this codebase
-- has no ALTER/migration mechanism — nothing reads or writes it any more. Single owner
-- (name + email) for v1; extend later via a comma-separated owner_email or a child table
-- if multiple recipients are ever needed.
CREATE TABLE IF NOT EXISTS module_plans (
    module TEXT PRIMARY KEY,
    delivery_date TEXT,
    owner_name TEXT NOT NULL DEFAULT '',
    owner_email TEXT NOT NULL DEFAULT '',
    ics_token TEXT NOT NULL,     -- random per-module secret; grants read access to the .ics feed only
    updated TEXT NOT NULL
);
-- Free-text production notes for the module, edited on the module page. Process notes,
-- not content, so they live here rather than in the tree (and are in the nightly dump).
ALTER TABLE module_plans ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';
ALTER TABLE module_plans ADD COLUMN IF NOT EXISTS notes_by TEXT NOT NULL DEFAULT '';
ALTER TABLE module_plans ADD COLUMN IF NOT EXISTS notes_updated TEXT;
-- Each unit's own agreed delivery date, independent of every other unit's — production
-- is scheduled per unit (see planning.ts), so there is one date per unit, not one for
-- the whole module. A unit with no row yet simply has no agreed date.
CREATE TABLE IF NOT EXISTS unit_plans (
    module TEXT NOT NULL,
    unit TEXT NOT NULL,
    delivery_date TEXT,
    updated TEXT NOT NULL,
    PRIMARY KEY (module, unit)
);
-- Internal QA of the Mandarin deliverables: one row per item that has a verdict (an item
-- with no row is simply 'to_review'), and the reviewers' comments on it. Items are keyed
-- 'video:<topic id>', 'activity:<module>/<unit>', 'brief:<module>/assignment-<n>' or
-- 'extra:<module>/[<unit>/]extra-<name>'. Review conversation, not content, so
-- it lives here rather than in the tree. reviewed_mtime is the file's mtime when the
-- verdict was given, so a file changed since then can be flagged for another look.
CREATE TABLE IF NOT EXISTS qa_reviews (
    item TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'to_review',
    status_by TEXT NOT NULL DEFAULT '',
    status_at TEXT,
    reviewed_mtime TEXT
);
CREATE TABLE IF NOT EXISTS qa_comments (
    id SERIAL PRIMARY KEY,
    item TEXT NOT NULL,
    body TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'comment',
    anchor_t REAL,
    anchor_line INTEGER,
    by TEXT NOT NULL,
    at TEXT NOT NULL,
    resolved BOOLEAN NOT NULL DEFAULT FALSE,
    resolved_by TEXT,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS qa_comments_item ON qa_comments(item);
-- Where a comment came from when it was not typed in the app: 'claude' for one written
-- through the MCP endpoint (mcp.ts) on someone's behalf. NULL for the app's own.
ALTER TABLE qa_comments ADD COLUMN IF NOT EXISTS via TEXT;
-- A suggestion made by selecting text in the subtitles or activity: the wording it replaces.
ALTER TABLE qa_comments ADD COLUMN IF NOT EXISTS original TEXT;
-- The item's file mtime when the comment was written: a file re-composed or edited since then
-- marks the comment as about an earlier version. NULL for comments from before this column.
ALTER TABLE qa_comments ADD COLUMN IF NOT EXISTS item_mtime TEXT;
-- Agreed changes the reviewers asked to remember: wherever ORIGINAL turns up again in the
-- Mandarin, the QA screen offers REPLACEMENT (or shows it for checking when only similar).
-- Never applied to files automatically. context is the English it translated, when known.
CREATE TABLE IF NOT EXISTS qa_memory (
    id SERIAL PRIMARY KEY,
    original TEXT NOT NULL,
    replacement TEXT NOT NULL,
    context TEXT,
    item TEXT,
    comment_id INTEGER,
    by TEXT NOT NULL,
    at TEXT NOT NULL
);
-- Personal API tokens for the MCP endpoint (Claude Desktop). Each belongs to one signed-in
-- person and acts as them; only the sha256 is stored, the token is shown once at creation.
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created TEXT NOT NULL,
    last_used TEXT,
    revoked BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS api_tokens_email ON api_tokens(email);
`;

export const DEFAULT_PREFS: Prefs = {
  operator: '',
  jobs: 1,                 // passed through to bcn --jobs
  parallel_jobs: 2,        // queue jobs running at once (never two on the same topic)
  theme: '',               // empty: let bcn resolve it
  poll_seconds: 15,
  module_columns: { en: true, zh: true },
  topic_layout: 'side',    // side | stacked
  // Where each remote-capable command (bcn bundle specs) runs: 'local' on the worker,
  // 'remote' always on a runner (waits for one), 'auto' on a runner when one that takes it
  // is online, else locally. Unlisted commands run locally.
  routing: { compose: 'auto' },
  routing_labels: {},      // command -> labels a runner must have to take it
};

export interface JobRow {
  id: number; created: string; started: string | null; finished: string | null; by: string | null;
  command: string; label: string; targets: string; args: string; state: string;
  exit_code: number | null; duration_ms: number | null; envelope: string | null; log: string | null;
  target_index: number; progress: string | null; last_event: string | null;
  cancel_requested: boolean; worker_id: string | null;
  pool: string; requires: string; runner_id: string | null; runner_name: string | null;
  lease_expires_at: string | null; snapshot_stamp: number | null;
  /** JSON list of the paths the job holds against other jobs; null holds its targets. */
  locks: string | null;
}

export interface RunnerRow {
  id: string; name: string; token_hash: string; labels: string; commands: string; slots: number;
  version: string; protocol: number | null; created: string; last_seen: string | null; revoked: boolean;
}

export interface ModulePlanRow {
  module: string; owner_name: string; owner_email: string;
  ics_token: string; updated: string;
  notes: string; notes_by: string; notes_updated: string | null;
}

export interface UnitPlanRow {
  module: string; unit: string; delivery_date: string | null; updated: string;
}

/** A QA item's verdict plus its comment counts, as the task list needs them. */
export interface QaReviewRow {
  item: string; status: string; status_by: string; status_at: string | null; reviewed_mtime: string | null;
  comments: number; open_comments: number; last_comment: string | null;
}

export interface QaCommentRow {
  id: number; item: string; body: string; kind: string; anchor_t: number | null; anchor_line: number | null;
  by: string; at: string; resolved: boolean; resolved_by: string | null; resolved_at: string | null;
  via: string | null; original: string | null; item_mtime: string | null;
}

export interface QaMemoryRow {
  id: number; original: string; replacement: string; context: string | null;
  item: string | null; comment_id: number | null; by: string; at: string;
}

export class DB {
  readonly pool: Pool;

  constructor(connectionString: string) {
    this.pool = new Pool({ connectionString });
  }

  /** Creates the schema if missing. Must be awaited once before the DB is used. */
  async init(): Promise<void> {
    await this.pool.query(SCHEMA);
  }

  async prefs(): Promise<Prefs> {
    const out: Record<string, unknown> = { ...DEFAULT_PREFS };
    const res = await this.pool.query<{ key: string; value: string }>('SELECT key, value FROM prefs');
    for (const row of res.rows) {
      try { out[row.key] = JSON.parse(row.value); } catch { /* ignore a damaged value */ }
    }
    return out as unknown as Prefs;
  }

  async setPrefs(values: Record<string, unknown>): Promise<Prefs> {
    for (const [k, v] of Object.entries(values)) {
      if (k in DEFAULT_PREFS) {
        await this.pool.query('INSERT INTO prefs(key, value) VALUES($1, $2) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
          [k, JSON.stringify(v)]);
      }
    }
    return this.prefs();
  }

  /** Loads a module's plan, creating it (with a fresh ICS token) on first access, so the
   *  feed URL is stable from the first time it's viewed rather than only after a save. */
  async getPlan(module: string): Promise<ModulePlanRow> {
    const res = await this.pool.query<ModulePlanRow>(
      'SELECT module, owner_name, owner_email, ics_token, updated, notes, notes_by, notes_updated FROM module_plans WHERE module=$1', [module]);
    if (res.rows[0]) return res.rows[0];
    const row: ModulePlanRow = {
      module, owner_name: '', owner_email: '',
      ics_token: randomBytes(24).toString('base64url'), updated: now(),
      notes: '', notes_by: '', notes_updated: null,
    };
    await this.pool.query(
      'INSERT INTO module_plans(module, owner_name, owner_email, ics_token, updated) VALUES($1, $2, $3, $4, $5) ON CONFLICT(module) DO NOTHING',
      [row.module, row.owner_name, row.owner_email, row.ics_token, row.updated]);
    const after = await this.pool.query<ModulePlanRow>(
      'SELECT module, owner_name, owner_email, ics_token, updated, notes, notes_by, notes_updated FROM module_plans WHERE module=$1', [module]);
    return after.rows[0] ?? row;
  }

  /** Updates owner fields; never touches ics_token, so an existing subscription never
   *  breaks on a plain edit. */
  async upsertPlan(module: string, fields: { owner_name?: string; owner_email?: string }): Promise<ModulePlanRow> {
    const current = await this.getPlan(module);
    const next = { ...current, ...fields, updated: now() };
    await this.pool.query(
      `INSERT INTO module_plans(module, owner_name, owner_email, ics_token, updated)
       VALUES($1, $2, $3, $4, $5)
       ON CONFLICT(module) DO UPDATE SET owner_name=excluded.owner_name,
         owner_email=excluded.owner_email, updated=excluded.updated`,
      [next.module, next.owner_name, next.owner_email, next.ics_token, next.updated]);
    return next;
  }

  /** Replaces the module's production notes, unless someone else saved since `expect`
   *  (the notes_updated the editor started from): then nothing is written and null is
   *  returned, so two people editing at once never silently overwrite each other. */
  async saveNotes(module: string, notes: string, by: string, expect: string | null): Promise<ModulePlanRow | null> {
    await this.getPlan(module);
    const res = await this.pool.query<ModulePlanRow>(
      `UPDATE module_plans SET notes=$2, notes_by=$3, notes_updated=$4
       WHERE module=$1 AND notes_updated IS NOT DISTINCT FROM $5
       RETURNING module, owner_name, owner_email, ics_token, updated, notes, notes_by, notes_updated`,
      // Millisecond precision (unlike now()): two saves in the same second must still differ.
      [module, notes, by, new Date().toISOString(), expect]);
    return res.rows[0] ?? null;
  }

  /** This unit's own agreed delivery date, or null if none has been set. */
  async getUnitPlans(module: string): Promise<Record<string, string | null>> {
    const res = await this.pool.query<UnitPlanRow>('SELECT * FROM unit_plans WHERE module=$1', [module]);
    const out: Record<string, string | null> = {};
    for (const row of res.rows) out[row.unit] = row.delivery_date;
    return out;
  }

  async upsertUnitPlan(module: string, unit: string, deliveryDate: string | null): Promise<void> {
    await this.pool.query(
      `INSERT INTO unit_plans(module, unit, delivery_date, updated) VALUES($1, $2, $3, $4)
       ON CONFLICT(module, unit) DO UPDATE SET delivery_date=excluded.delivery_date, updated=excluded.updated`,
      [module, unit, deliveryDate, now()]);
  }

  /** Every unit's agreed date across every module with at least one set, for the
   *  Programme page's cross-module summary. */
  async allUnitPlans(): Promise<UnitPlanRow[]> {
    const res = await this.pool.query<UnitPlanRow>('SELECT * FROM unit_plans');
    return res.rows;
  }

  // -- Mandarin QA ------------------------------------------------------------------------------

  /** Every item with a verdict or a comment, keyed by item. */
  async qaReviews(): Promise<Map<string, QaReviewRow>> {
    const res = await this.pool.query<QaReviewRow>(
      `SELECT i.item, COALESCE(r.status, 'to_review') AS status, COALESCE(r.status_by, '') AS status_by,
              r.status_at, r.reviewed_mtime,
              COALESCE(c.comments, 0)::int AS comments, COALESCE(c.open_comments, 0)::int AS open_comments, c.last_comment
       FROM (SELECT item FROM qa_reviews UNION SELECT item FROM qa_comments) i
       LEFT JOIN qa_reviews r ON r.item = i.item
       LEFT JOIN (SELECT item, COUNT(*) AS comments, COUNT(*) FILTER (WHERE NOT resolved) AS open_comments,
                         MAX(at) AS last_comment FROM qa_comments GROUP BY item) c ON c.item = i.item`);
    return new Map(res.rows.map((r) => [r.item, r]));
  }

  async qaComments(item: string): Promise<QaCommentRow[]> {
    const res = await this.pool.query<QaCommentRow>('SELECT * FROM qa_comments WHERE item=$1 ORDER BY at, id', [item]);
    return res.rows;
  }

  async setQaStatus(item: string, status: string, by: string, mtime: string | null): Promise<void> {
    await this.pool.query(
      `INSERT INTO qa_reviews(item, status, status_by, status_at, reviewed_mtime) VALUES($1, $2, $3, $4, $5)
       ON CONFLICT(item) DO UPDATE SET status=excluded.status, status_by=excluded.status_by,
         status_at=excluded.status_at, reviewed_mtime=excluded.reviewed_mtime`,
      [item, status, by, new Date().toISOString(), mtime]);
  }

  async addQaComment(c: { item: string; body: string; kind: string; anchor_t: number | null; anchor_line: number | null; by: string; via?: string | null; original?: string | null; item_mtime?: string | null }): Promise<QaCommentRow> {
    const res = await this.pool.query<QaCommentRow>(
      `INSERT INTO qa_comments(item, body, kind, anchor_t, anchor_line, by, at, via, original, item_mtime) VALUES($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING *`,
      [c.item, c.body, c.kind, c.anchor_t, c.anchor_line, c.by, new Date().toISOString(), c.via ?? null, c.original ?? null, c.item_mtime ?? null]);
    return res.rows[0];
  }

  async qaComment(id: number): Promise<QaCommentRow | null> {
    const res = await this.pool.query<QaCommentRow>('SELECT * FROM qa_comments WHERE id=$1', [id]);
    return res.rows[0] ?? null;
  }

  async resolveQaComment(id: number, resolved: boolean, by: string): Promise<QaCommentRow | null> {
    const res = await this.pool.query<QaCommentRow>(
      'UPDATE qa_comments SET resolved=$2, resolved_by=$3, resolved_at=$4 WHERE id=$1 RETURNING *',
      [id, resolved, resolved ? by : null, resolved ? new Date().toISOString() : null]);
    return res.rows[0] ?? null;
  }

  async deleteQaComment(id: number): Promise<void> {
    await this.pool.query('DELETE FROM qa_comments WHERE id=$1', [id]);
  }

  async qaMemory(): Promise<QaMemoryRow[]> {
    const res = await this.pool.query<QaMemoryRow>('SELECT * FROM qa_memory ORDER BY at, id');
    return res.rows;
  }

  async addQaMemory(m: Omit<QaMemoryRow, 'id' | 'at'>): Promise<QaMemoryRow> {
    const res = await this.pool.query<QaMemoryRow>(
      'INSERT INTO qa_memory(original, replacement, context, item, comment_id, by, at) VALUES($1, $2, $3, $4, $5, $6, $7) RETURNING *',
      [m.original, m.replacement, m.context, m.item, m.comment_id, m.by, new Date().toISOString()]);
    return res.rows[0];
  }

  async qaMemoryEntry(id: number): Promise<QaMemoryRow | null> {
    const res = await this.pool.query<QaMemoryRow>('SELECT * FROM qa_memory WHERE id=$1', [id]);
    return res.rows[0] ?? null;
  }

  async deleteQaMemory(id: number): Promise<void> {
    await this.pool.query('DELETE FROM qa_memory WHERE id=$1', [id]);
  }

  async close(): Promise<void> { await this.pool.end(); }
}
