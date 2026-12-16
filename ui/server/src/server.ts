// HTTP server: JSON API, server-sent events, the app, and files from the root.
//
// Host/Origin are still checked (so a foreign web page cannot drive this API from a
// victim's browser via CSRF-style requests), but the allowed hostnames are configurable
// via ALLOWED_HOSTS, since this now typically runs behind a reverse proxy on a real
// hostname rather than only ever being reached at localhost. Login (see auth.ts) is the
// actual access control; this check is a defense-in-depth CSRF guard, not the only gate.
import { copyFileSync, createReadStream, createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import type { IncomingMessage } from 'node:http';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { basename, dirname, extname, join, relative, resolve, sep } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import cookie from '@fastify/cookie';
import extractZip from 'extract-zip';
import Fastify, { type FastifyInstance, type FastifyReply, type FastifyRequest } from 'fastify';
import type {
  AnyEnvelope, BcnDiagnosticsEnvelope, BcnDoceditEnvelope, BcnEditEnvelope, BcnReviewEnvelope, BcnStatusEnvelope, BcnSyncEnvelope, BcnThemecheckEnvelope,
  BootResponse, JobArgs, ModuleNotesRequest, QaCommentRequest, QaItemResponse, QaListResponse, QaMemoryRequest, QaMemoryResponse, QaResolveRequest, QaStatusRequest, ModulePlanRemindResponse, ModulePlanRequest, ModulePlanResponse, PlansSummaryResponse, ShowEnvelope, UnitPlanRequest,
} from '@beacon/shared';
import type { App } from './app.js';
import { SESSION_COOKIE } from './auth.js';
import { Backups } from './backups.js';
import { BadRequest, BcnError, Forbidden } from './errors.js';
import { buildIcs, type IcsEvent } from './ics.js';
import { LOCAL, overlaps, VALUE_ARGS } from './jobs.js';
import { INTERNAL_AS_HEADER, INTERNAL_HEADER, registerMcpRoutes } from './mcp.js';
import { mimeType, withCharset } from './mime.js';
import { MediaStore } from './media-store.js';
import { computeModulePlan, moduleTopicsFor } from './planning.js';
import { buildQaItems, type QaFiles, QA_COMMENT_MAX, QA_ITEM, QA_KINDS, QA_ORIGINAL_MAX, QA_STATUSES, toQaComment, toQaMemory } from './qa.js';
import { registerRunnerRoutes, RUNNER_PATH } from './runner-api.js';
import { now, pyJson, sha256, stamp } from './util.js';

const BODY_MAX = 5 * 1024 * 1024;
const UPLOAD_MAX = 500 * 1024 * 1024;
// A whole-programme --full backup can run to many GB of video across every module; the
// other uploads (a handover batch, a translation return) stay at UPLOAD_MAX, so only the
// one route that needs it pays for a bigger Fastify bodyLimit override.
const TRANSFER_UPLOAD_MAX = 20 * 1024 * 1024 * 1024;
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);
const TOPIC = '^[A-Z]{2}\\d{4}-U\\d{2}-T\\d{2}$';
const MODULE = '^[A-Z]{2}\\d{4}$';
// The feed's secret lives in the path, not a query string: some calendar clients
// (desktop Outlook among them) silently drop query parameters when subscribing to an
// internet calendar, which otherwise turns every ICS fetch into a 404.
const ICS_PATH = /^\/api\/module\/[A-Z]{2}\d{4}\/plan\/[^/]+\/calendar\.ics$/;
const PING_MS = 15_000;
const ADMIN_EMAILS = new Set((process.env.ADMIN_EMAILS || '').split(',').map((e) => e.trim().toLowerCase()).filter(Boolean));
// The Claude Desktop extension (ui/desktop-extension/), built by its own `npm run build`.
const EXTENSION_PATH = process.env.NUCS_EXTENSION_PATH
  || join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'desktop-extension', 'dist', 'nucs.mcpb');
const SSE_BACKLOG = 4 * 1024 * 1024;  // a tab that falls this far behind is dropped; it resyncs on reconnect

/** localhost, plus any hostnames in ALLOWED_HOSTS (comma-separated, e.g. beacon.example.org). */
const ALLOWED_HOSTS = new Set([...LOCAL_HOSTS, ...(process.env.ALLOWED_HOSTS || '').split(',').map((h) => h.trim()).filter(Boolean)]);

type Query = Record<string, string | undefined>;
type Req = FastifyRequest<{ Params: Record<string, string>; Querystring: Query }>;

function hostname(value: string): string {
  if (value.startsWith('[')) return value.slice(0, value.indexOf(']') + 1);
  return value.split(':')[0];
}

function allowed(req: FastifyRequest): boolean {
  if (!ALLOWED_HOSTS.has(hostname(req.headers.host || ''))) return false;
  const origin = req.headers.origin;
  if (origin) {
    try {
      if (!ALLOWED_HOSTS.has(new URL(origin).hostname)) return false;
    } catch { return false; }
  }
  return true;
}

/** Every body arrives as a stream; routes read it as JSON, or stream it (uploads). */
async function readJson(req: FastifyRequest): Promise<Record<string, unknown>> {
  const n = Number(req.headers['content-length'] || 0);
  if (n > BODY_MAX) throw new BadRequest('Request too large.');
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req.body as IncomingMessage ?? []) {
    size += chunk.length;
    if (size > BODY_MAX) throw new BadRequest('Request too large.');
    chunks.push(chunk);
  }
  const text = Buffer.concat(chunks).toString('utf8');
  let data: unknown;
  try { data = JSON.parse(text || '{}'); } catch (e) { throw new BadRequest((e as Error).message); }
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new BadRequest('Expected a JSON object.');
  return data as Record<string, unknown>;
}

function toInt(value: unknown, name: string): number {
  const n = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN;
  if (!Number.isFinite(n)) throw new BadRequest(`'${name}' must be a whole number.`);
  return Math.trunc(n);
}
const NOTES_MAX = 20_000;
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

export interface ServerOptions {
  app: App;
  staticDir?: string;
  /** Test-only: skips the session check entirely. Never read from an environment
   *  variable, so it can only be turned on by a test harness passing it explicitly,
   *  never by an environment misconfiguration in a real deployment. */
  testDisableAuth?: boolean;
}

// Reachable without a session: the login flow itself, and the SPA shell/static assets
// (the app needs to load far enough to show a login form). Every other /api/* route
// requires a valid session cookie.
const PUBLIC_PATHS = new Set(['/api/auth/request-link', '/api/auth/verify', '/api/auth/logout', '/api/auth/me']);
// Routes that also take a personal API token (api-tokens.ts) in place of the session
// cookie: the MCP endpoint, and the one upload the Claude Desktop extension makes for
// import_from_disk and upload_subtitles_from_disk. Nowhere else: a token is not a way into
// the rest of the API.
const BEARER_PATHS = new Set(['/mcp', '/api/intake/upload']);
const BEARER_TOPIC_MEDIA = /^\/api\/topic\/[A-Z]{2}\d{4}-U\d{2}-T\d{2}\/(media|subtitles\/align)$/;

/** Who a request acts as, and whether it came through Claude (the MCP endpoint). */
type Who = FastifyRequest & { email?: string; via?: 'claude' };

export async function buildServer({ app, staticDir, testDisableAuth }: ServerOptions): Promise<FastifyInstance> {
  // Live event streams never finish by themselves, so closing must not wait for them.
  const f = Fastify({ logger: false, exposeHeadRoutes: true, bodyLimit: UPLOAD_MAX, forceCloseConnections: true });
  // Node's http.Server defaults requestTimeout to 5 minutes (a slow-loris mitigation): any
  // request whose body is not fully received by then is silently aborted, truncating
  // whatever had arrived rather than erroring clearly. A large upload (video, a full-backup
  // zip) on a slow connection can easily take longer than that, so it is disabled here —
  // every upload route already bounds size with its own bodyLimit, and every route needs a
  // session cookie except the handful of public auth/static paths.
  f.server.requestTimeout = 0;
  await f.register(cookie);
  const streams = new Set<import('node:http').ServerResponse>();
  f.addHook('onClose', async () => { for (const res of streams) res.end(); });
  f.removeAllContentTypeParsers();
  f.addContentTypeParser('*', (_req, payload, done) => done(null, payload));

  // MCP tools call this API in-process (fastify.inject, see mcp.ts) as the token's owner.
  // They prove it with this secret, made fresh on every start and never sent anywhere; a
  // request from outside that carries the header with any other value is refused.
  const internalSecret = randomBytes(32).toString('hex');
  const isInternal = (v: unknown) => typeof v === 'string' && v.length === internalSecret.length
    && timingSafeEqual(Buffer.from(v), Buffer.from(internalSecret));

  f.addHook('onRequest', async (req, reply) => {
    if (!allowed(req)) return reply.code(403).send({ error: 'Requests are accepted from localhost only.' });
    reply.header('Cache-Control', 'no-store');
    reply.header('X-Content-Type-Options', 'nosniff');
    const path = (req.raw.url || '').split('?')[0];
    const who = req as Who;
    if (req.headers[INTERNAL_HEADER] !== undefined) {
      if (!isInternal(req.headers[INTERNAL_HEADER])) return reply.code(403).send({ error: 'Forbidden.' });
      who.email = String(req.headers[INTERNAL_AS_HEADER] || '');
      who.via = 'claude';
      return;
    }
    if ((BEARER_PATHS.has(path) || BEARER_TOPIC_MEDIA.test(path)) && req.headers.authorization) {
      const email = await app.tokens.verify(req.headers.authorization, testDisableAuth);
      if (!email) return reply.code(401).send({ error: 'This NUCS API token is not valid, or has been revoked.' });
      who.email = email;
      who.via = 'claude';
      return;
    }
    if (path === '/mcp') return reply.code(401).send({ error: 'A NUCS API token is required (Authorization: Bearer nucs_...).' });
    // The ICS feed is fetched by calendar clients (Outlook, Apple Calendar), which cannot
    // send a session cookie. It carries its own per-module secret token instead, checked
    // inside the route handler itself — this carve-out is a single literal route shape and
    // opens nothing else under /api/*. Runners (runner-api.ts) are machines, not people: every
    // /api/runner/ route checks the runner's own bearer token instead.
    const guarded = !testDisableAuth
      && (path.startsWith('/files/') || (path.startsWith('/api/') && !PUBLIC_PATHS.has(path) && !ICS_PATH.test(path)
        && !path.startsWith(RUNNER_PATH)));
    if (guarded) {
      const session = await app.auth.session(req.cookies[SESSION_COOKIE]);
      if (!session) return reply.code(401).send({ error: 'Sign in required.' });
      (req as FastifyRequest & { email?: string }).email = session.email;
    }
  });

  f.setErrorHandler((err: Error & { statusCode?: number }, _req, reply) => {
    if (err instanceof BadRequest) return reply.code(400).send({ error: err.message });
    if (err instanceof Forbidden) return reply.code(403).send({ error: err.message });
    if (err instanceof BcnError) return reply.code(502).send({ error: err.message });
    if (err.statusCode && err.statusCode < 500) return reply.code(err.statusCode).send({ error: err.message });
    return reply.code(500).send({ error: err.message || 'Internal error.' });
  });

  f.setNotFoundHandler((_req, reply) => reply.code(404).send({ error: 'Not found.' }));

  // -- login (email magic link) ----------------------------------------------------------------
  const cookieOpts = { path: '/', httpOnly: true, sameSite: 'lax' as const, secure: app.auth.cookieSecure };

  f.post('/api/auth/request-link', async (req) => {
    const data = await readJson(req);
    const email = typeof data.email === 'string' ? data.email : '';
    await app.auth.requestLink(email);
    // Deliberately the same response whether or not the address is allowed or exists, so
    // this endpoint cannot be used to enumerate valid addresses.
    return { ok: true };
  });

  f.get('/api/auth/verify', async (req: Req, reply) => {
    const token = String(req.query.token || '');
    const sessionToken = await app.auth.verify(token);
    if (!sessionToken) return reply.type('text/html; charset=utf-8').code(400)
      .send('<!doctype html><title>Sign-in link expired</title><p>This sign-in link is invalid or has expired. '
        + 'Go back and request a new one.</p>');
    reply.setCookie(SESSION_COOKIE, sessionToken, cookieOpts);
    return reply.redirect('/');
  });

  f.get('/api/auth/me', async (req: Req) => {
    const session = await app.auth.session(req.cookies[SESSION_COOKIE]);
    return { email: session?.email ?? null };
  });

  f.post('/api/auth/logout', async (req: Req, reply) => {
    await app.auth.logout(req.cookies[SESSION_COOKIE]);
    reply.clearCookie(SESSION_COOKIE, { path: '/' });
    return { ok: true };
  });

  // -- API ------------------------------------------------------------------------------------
  f.get('/api/boot', async (req: Req): Promise<BootResponse> => ({
    root: app.root, prefs: await app.db.prefs(), operator: await app.operator(), warnings: app.warnings, admin: isAdmin(req),
    doctor: app.doctor, codes: app.codes, status_version: app.status.version,
  }));

  f.get('/api/status', async (_req, reply) => {
    const env = await app.status.get();
    if (!env) return reply.code(503).send({ error: app.status.error || 'Status is not available yet.' });
    return { ...env, version: app.status.version, jobs_running: await app.jobs.running() };
  });

  f.post('/api/status/refresh', async () => {
    app.clearQueryCache();
    await app.status.refresh('requested');
    return { version: app.status.version };
  });

  f.get(`/api/topic/:id(${TOPIC})`, async (req: Req) => {
    const id = req.params.id;
    const rel = app.targetRel(id);
    const path = app.targetPath(rel);
    if (req.query.verify) return app.bcn.query<BcnStatusEnvelope>('status', [path, '--verify']);
    const show = await app.cachedQuery<ShowEnvelope>(`show|${rel}`, 30_000, 'show', [path, '--asset-prefix', '/files/']);
    const env = await app.status.get();
    const row = env?.results?.find((r) => r.topic === id) ?? null;
    return { show, status: row };
  });

  // Script editing: bcn edit does the writing and checking; this only moves text.
  const editTextFile = (text: string): string => {
    const d = join(app.dataDir, 'edits');
    mkdirSync(d, { recursive: true });
    const old = readdirSync(d).filter((n) => n.endsWith('.md')).sort();
    for (const name of old.slice(0, Math.max(0, old.length - 50))) {
      try { unlinkSync(join(d, name)); } catch { /* already gone */ }
    }
    const file = join(d, `${stamp()}.md`);
    writeFileSync(file, text, 'utf8');
    return file;
  };
  const langOf = (v: unknown) => (v === 'zh' ? 'zh' : 'en');

  f.get(`/api/topic/:id(${TOPIC})/source`, async (req: Req) => {
    const rel = app.targetRel(req.params.id);
    const lang = req.query.lang ?? 'en';
    if (lang !== 'en' && lang !== 'zh') throw new BadRequest('lang must be en or zh');
    const p = join(app.root, rel, lang === 'en' ? 'topic.md' : 'topic.zh.md');
    const relPath = relative(app.root, p);
    if (!existsSync(p) || !statSync(p).isFile()) return { exists: false, text: '', sha256: null, path: relPath };
    const data = readFileSync(p);
    return { exists: true, text: data.toString('utf8').replace(/^﻿/, ''), sha256: sha256(data), path: relPath };
  });

  // Validate unsaved text (bcn edit --dry-run). Read-only, so it runs directly rather than as a job.
  f.post(`/api/topic/:id(${TOPIC})/check`, async (req: Req) => {
    const rel = app.targetRel(req.params.id);
    const data = await readJson(req);
    const file = editTextFile(String(data.text ?? ''));
    try {
      return await app.bcn.query<BcnEditEnvelope>('edit', [app.targetPath(rel), '--from', file, '--lang', langOf(data.lang), '--dry-run'], 60_000);
    } finally {
      try { unlinkSync(file); } catch { /* fine */ }
    }
  });

  const saveEdit = async (rel: string, lang: 'en' | 'zh', file: string, expectSha: unknown, overwrite: unknown, operator: string) => {
    const args: JobArgs = { from: file, lang };
    if (expectSha && !overwrite) args.expect_sha = String(expectSha);
    return app.jobs.submit('edit', [rel], args, `edit ${lang === 'zh' ? 'topic.zh.md' : 'topic.md'} · ${rel}`, operator);
  };

  f.post(`/api/topic/:id(${TOPIC})/save`, async (req: Req, reply) => {
    const rel = app.targetRel(req.params.id);
    const data = await readJson(req);
    const lang = langOf(data.lang);
    const job = await saveEdit(rel, lang, editTextFile(String(data.text ?? '')), data.expect_sha, data.overwrite, await app.operator());
    return reply.code(202).send(job);
  });

  // -- module document editing (course-map.md, a unit's activity.md, assignment-N.md) ---------
  // bcn docedit is the sole authority on which relative names count as an editable module
  // document; this just splits "KV7016/course-map.md" into the module and the doc's path
  // relative to it, and keeps the whole thing inside the root (reusing app.safePath).
  function modDocPath(raw: string): { module: string; relDoc: string; abs: string; relPath: string } {
    const abs = app.safePath(raw);
    const relPath = relative(app.root, abs);
    const parts = relPath.split(sep);
    if (parts.length < 2 || !new RegExp(MODULE).test(parts[0])) throw new BadRequest(`'${raw}' is not a module document.`);
    return { module: parts[0], relDoc: parts.slice(1).join('/'), abs, relPath };
  }

  // A translation of one module document, dropped on the Transfer page's grid: an assignment
  // brief, a unit activity, or an additional document (extra-<name>.md), given by its English
  // path. It goes through bcn translation --import as a returned batch of one, under the flat
  // name that import recognises (KV7016-U01-activity.zh.md), so it gets the batch's own checks
  // (required headings, quiz parity, an extra's headings). The job holds only the Mandarin
  // file, so it never waits behind a compose elsewhere in the module.
  const TRANSLATABLE_DOC = /^(assignment-\d+|U\d{2}\/activity|(?:U\d{2}\/)?extra-[A-Za-z0-9_-]+)\.md$/;
  const DOC_UPLOAD_MAX = 5 * 1024 * 1024;
  f.post('/api/moddoc/translation', { bodyLimit: DOC_UPLOAD_MAX }, async (req: Req, reply) => {
    if ((req as Who).via) throw new Forbidden('Translations of module documents are uploaded in the app, not through Claude.');
    const { module, relDoc, abs } = modDocPath(String(req.query.path ?? ''));
    if (!TRANSLATABLE_DOC.test(relDoc)) {
      throw new BadRequest(`'${relDoc}' is not a document with a translation (an assignment brief, a unit activity or an extra-<name>.md).`);
    }
    if (!existsSync(abs)) throw new BadRequest(`${module}/${relDoc} does not exist, so there is nothing for a translation to match.`);
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > DOC_UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    const zhRel = relDoc.replace(/\.md$/, '.zh.md');
    const returned = join(app.root, 'translation', 'returned');
    mkdirSync(returned, { recursive: true });
    const dir = mkdtempSync(join(returned, `doc-${stamp()}-`));
    await pipeline(req.body as IncomingMessage, createWriteStream(join(dir, `${module}-${zhRel.replace('/', '-')}`)));
    const unit = relDoc.includes('/') ? relDoc.split('/')[0] : null;
    const job = await app.jobs.submit('translation', [unit ? `${module}/${unit}` : module], { import: dir },
      `translated ${relDoc} ${viaLabel(req, 'upload')} · ${module}`, await jobBy(req), LOCAL, [`${module}/${zhRel}`]);
    return reply.code(202).send(job);
  });

  f.get('/api/moddoc', async (req: Req) => {
    const { abs, relPath } = modDocPath(String(req.query.path ?? ''));
    if (!existsSync(abs) || !statSync(abs).isFile()) return { exists: false, text: '', sha256: null, path: relPath };
    const data = readFileSync(abs);
    return { exists: true, text: data.toString('utf8').replace(/^﻿/, ''), sha256: sha256(data), path: relPath };
  });

  // Validate unsaved text (bcn docedit --dry-run). Read-only, so it runs directly rather than as a job.
  f.post('/api/moddoc/check', async (req: Req) => {
    const { module, relDoc } = modDocPath(String(req.query.path ?? ''));
    const data = await readJson(req);
    const file = editTextFile(String(data.text ?? ''));
    try {
      return await app.bcn.query<BcnDoceditEnvelope>('docedit', [app.targetPath(module), '--doc', relDoc, '--from', file, '--dry-run'], 60_000);
    } finally {
      try { unlinkSync(file); } catch { /* fine */ }
    }
  });

  f.post('/api/moddoc/save', async (req: Req, reply) => {
    const { module, relDoc } = modDocPath(String(req.query.path ?? ''));
    const data = await readJson(req);
    const file = editTextFile(String(data.text ?? ''));
    const args: JobArgs = { doc: relDoc, from: file };
    if (data.expect_sha && !data.overwrite) args.expect_sha = String(data.expect_sha);
    // The job's target is the specific doc, not the whole module: the scheduler's overlap
    // check (jobs.ts's overlaps()) treats one target as blocking another whenever one is a
    // path-prefix of the other, so a module-wide target would make saving course-map.md wait
    // behind any unrelated video job running on a topic underneath that module. docedit only
    // ever writes the one file named here, so only another job on that same file (or a
    // genuinely module-wide job, which does read module documents) needs to serialize with it.
    // scheduler.ts's argv() strips this back down to the module directory for the actual bcn
    // invocation, since docedit takes a module path positionally.
    const job = await app.jobs.submit('docedit', [`${module}/${relDoc}`], args, `edit ${relDoc} · ${module}`, await app.operator());
    return reply.code(202).send(job);
  });

  // Delete an assignment brief (bcn docedit --delete): the English and its translation go to
  // the module's .history/ and their PDFs are removed. bcn decides what may be deleted (only
  // assignment-N.md); the job holds both files, since it removes the .zh.md as well.
  f.post('/api/moddoc/delete', async (req: Req, reply) => {
    if ((req as Who).via) throw new Forbidden('Assignment briefs are deleted in the app, not through Claude.');
    const { module, relDoc, abs } = modDocPath(String(req.query.path ?? ''));
    if (!/^assignment-\d+\.md$/.test(relDoc)) throw new BadRequest(`'${relDoc}' is not an assignment brief; only those can be deleted.`);
    if (!existsSync(abs)) throw new BadRequest(`${module}/${relDoc} does not exist.`);
    const en = `${module}/${relDoc}`;
    const job = await app.jobs.submit('docedit', [en], { doc: relDoc, delete: true }, `delete ${relDoc} · ${module}`,
      await jobBy(req), LOCAL, [en, en.replace(/\.md$/, '.zh.md')]);
    return reply.code(202).send(job);
  });

  f.get('/api/diagnostics', async (req: Req) => {
    const rel = app.targetRel(req.query.path ?? '.');
    return app.cachedQuery<BcnDiagnosticsEnvelope>(`diagnostics|${rel}`, 10_000, 'diagnostics', [app.targetPath(rel)]);
  });

  // Both directions as dry runs. They only stat files, so no cloud download is triggered.
  f.get('/api/sync', async () => {
    const [pull, push] = await Promise.all([
      app.cachedQuery<BcnSyncEnvelope>('sync|pull', 20_000, 'sync', [app.root, '--pull', '--dry-run']),
      app.cachedQuery<BcnSyncEnvelope>('sync|push', 20_000, 'sync', [app.root, '--push', '--dry-run']),
    ]);
    return { pull, push };
  });

  f.get('/api/review', async (req: Req) => {
    const rel = app.targetRel(req.query.path ?? '.');
    return app.cachedQuery<BcnReviewEnvelope>(`review|${rel}`, 10_000, 'review', [app.targetPath(rel)]);
  });

  // -- delivery planning: backward-scheduled unit scripts/recording/editing, milestones, ICS, reminders -
  // Each unit's date is when its English subtitles must be ready for translation (planning.ts).
  const fmtMinutes = (min: number): string => {
    if (min < 60) return `${Math.round(min)} min`;
    const h = Math.floor(min / 60);
    const m = Math.round(min % 60);
    return m ? `${h}h ${m}m` : `${h}h`;
  };
  const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

  async function planFor(module: string): Promise<ModulePlanResponse> {
    const row = await app.db.getPlan(module);
    const unitDates = await app.db.getUnitPlans(module);
    const status = await app.status.get();
    const topics = status ? moduleTopicsFor(status, module) : [];
    const plan = computeModulePlan(topics, unitDates);
    const icsUrl = `${app.auth.baseUrl}/api/module/${module}/plan/${row.ics_token}/calendar.ics`;
    return {
      module, ownerName: row.owner_name, ownerEmail: row.owner_email, icsUrl, plan,
      notes: row.notes, notesBy: row.notes_by, notesUpdated: row.notes_updated,
    };
  }

  f.get(`/api/module/:name(${MODULE})/plan`, async (req: Req) => planFor(req.params.name));

  f.put(`/api/module/:name(${MODULE})/plan`, async (req: Req) => {
    const data = await readJson(req) as ModulePlanRequest;
    const fields: { owner_name?: string; owner_email?: string } = {};
    if ('ownerName' in data) fields.owner_name = String(data.ownerName ?? '');
    if ('ownerEmail' in data) {
      const email = String(data.ownerEmail ?? '');
      if (email && !email.includes('@')) throw new BadRequest('ownerEmail does not look like an email address.');
      fields.owner_email = email;
    }
    await app.db.upsertPlan(req.params.name, fields);
    return planFor(req.params.name);
  });

  // Production notes: free text, saved whole. expectUpdated is the notesUpdated the editor
  // started from; if someone else has saved since, refuse with 409 and their current notes.
  f.put(`/api/module/:name(${MODULE})/notes`, async (req: Req, reply) => {
    const data = await readJson(req) as unknown as ModuleNotesRequest;
    if (typeof data.notes !== 'string') throw new BadRequest('notes must be a string.');
    if (data.notes.length > NOTES_MAX) throw new BadRequest(`Notes are limited to ${NOTES_MAX} characters.`);
    const expect = data.expectUpdated ?? null;
    if (expect !== null && typeof expect !== 'string') throw new BadRequest('expectUpdated must be a string or null.');
    const saved = await app.db.saveNotes(req.params.name, data.notes, (await app.operator()) || 'ui', expect);
    const out = await planFor(req.params.name);
    if (!saved) return reply.code(409).send({ ...out, error: `${out.notesBy || 'Someone'} saved these notes while you were editing.` });
    return out;
  });

  // -- Mandarin QA ------------------------------------------------------------------------------
  // The task list is built from bcn status (what exists) plus the UI database (verdicts and
  // comments). Comments are signed with the session's email, not the shared operator name,
  // since a QA trail is only useful if it says who said what.
  const whoAmI = async (req: Req) => (req as FastifyRequest & { email?: string }).email || (await app.operator()) || 'ui';
  const qaFiles: QaFiles = {
    mtime: (rel) => { try { return statSync(app.safePath(rel)).mtime.toISOString(); } catch { return null; } },
    exists: (rel) => { try { return statSync(app.safePath(rel)).isFile(); } catch { return false; } },
    json: (rel) => { try { return JSON.parse(readFileSync(app.safePath(rel), 'utf8')); } catch { return null; } },
  };
  async function qaItems() {
    const env = await app.status.get();
    if (!env) throw new BcnError(app.status.error || 'Programme status is not available yet.');
    return buildQaItems(env, await app.db.qaReviews(), qaFiles);
  }
  async function qaItem(item: string) {
    if (!QA_ITEM.test(item)) throw new BadRequest(`'${item}' is not a QA item.`);
    const found = (await qaItems()).find((i) => i.item === item);
    if (!found) throw new BadRequest(`${item} is not ready for QA: its Mandarin file does not exist yet.`);
    return found;
  }
  async function qaDetail(req: Req, item: string): Promise<QaItemResponse> {
    const me = (req as FastifyRequest & { email?: string }).email || (await app.operator()) || null;
    const found = await qaItem(item);
    return { item: found, comments: (await app.db.qaComments(item)).map((c) => toQaComment(c, me, found.mtime)),
      memory: (await app.db.qaMemory()).map(toQaMemory) };
  }
  /** An optional piece of selected wording: trimmed, bounded, null when absent or blank. */
  function wording(v: unknown, field: string): string | null {
    if (v === undefined || v === null) return null;
    if (typeof v !== 'string') throw new BadRequest(`${field} must be text.`);
    const t = v.trim();
    if (t.length > QA_ORIGINAL_MAX) throw new BadRequest(`${field} is limited to ${QA_ORIGINAL_MAX} characters.`);
    return t || null;
  }
  const qaChanged = (item: string) => app.bus.publish({ type: 'qa', item });

  f.get('/api/qa', async (): Promise<QaListResponse> => ({ items: await qaItems() }));
  f.get('/api/qa/item/:item', async (req: Req) => qaDetail(req, req.params.item));

  f.put('/api/qa/item/:item/status', async (req: Req) => {
    const data = await readJson(req) as unknown as QaStatusRequest;
    if (!QA_STATUSES.includes(data.status)) throw new BadRequest(`status must be one of ${QA_STATUSES.join(', ')}.`);
    const item = await qaItem(req.params.item);
    await app.db.setQaStatus(item.item, data.status, await whoAmI(req), item.mtime);
    qaChanged(item.item);
    return qaDetail(req, item.item);
  });

  f.post('/api/qa/item/:item/comments', async (req: Req) => {
    const data = await readJson(req) as unknown as QaCommentRequest;
    const body = typeof data.body === 'string' ? data.body.trim() : '';
    if (!body) throw new BadRequest('A comment needs some text.');
    if (body.length > QA_COMMENT_MAX) throw new BadRequest(`Comments are limited to ${QA_COMMENT_MAX} characters.`);
    const kind = data.kind ?? 'comment';
    if (!QA_KINDS.includes(kind)) throw new BadRequest(`kind must be one of ${QA_KINDS.join(', ')}.`);
    const anchorT = data.anchorT ?? null;
    if (anchorT !== null && (typeof anchorT !== 'number' || !Number.isFinite(anchorT) || anchorT < 0)) throw new BadRequest('anchorT must be a number of seconds.');
    const anchorLine = data.anchorLine ?? null;
    if (anchorLine !== null && (!Number.isInteger(anchorLine) || anchorLine < 1)) throw new BadRequest('anchorLine must be a line number.');
    const original = wording(data.original, 'original');
    if (original && kind !== 'suggestion') throw new BadRequest('Only a suggestion replaces selected wording.');
    const item = await qaItem(req.params.item);
    await app.db.addQaComment({ item: item.item, body, kind, anchor_t: anchorT, anchor_line: anchorLine, by: await whoAmI(req), via: (req as Who).via ?? null, original, item_mtime: item.mtime });
    qaChanged(item.item);
    return qaDetail(req, item.item);
  });

  f.patch('/api/qa/comments/:id(^\\d+$)', async (req: Req, reply) => {
    const data = await readJson(req) as unknown as QaResolveRequest;
    if (typeof data.resolved !== 'boolean') throw new BadRequest('resolved must be true or false.');
    const row = await app.db.resolveQaComment(Number(req.params.id), data.resolved, await whoAmI(req));
    if (!row) return reply.code(404).send({ error: 'No such comment.' });
    qaChanged(row.item);
    return qaDetail(req, row.item);
  });

  f.delete('/api/qa/comments/:id(^\\d+$)', async (req: Req, reply) => {
    const row = await app.db.qaComment(Number(req.params.id));
    if (!row) return reply.code(404).send({ error: 'No such comment.' });
    const me = await whoAmI(req);
    if (row.by.toLowerCase() !== me.toLowerCase() && !isAdmin(req)) throw new Forbidden('Only the person who wrote a comment can delete it.');
    await app.db.deleteQaComment(row.id);
    qaChanged(row.item);
    return qaDetail(req, row.item);
  });

  // Agreed changes, shared across the course: one reviewer remembering a change makes it show
  // up on every QA screen where that wording appears. Suggestions only; files are never edited.
  const memoryList = async (): Promise<QaMemoryResponse> => ({ memory: (await app.db.qaMemory()).map(toQaMemory) });
  f.get('/api/qa/memory', memoryList);
  f.post('/api/qa/memory', async (req: Req) => {
    const data = await readJson(req) as unknown as QaMemoryRequest;
    const original = wording(data.original, 'original');
    const replacement = wording(data.replacement, 'replacement');
    if (!original || !replacement) throw new BadRequest('A remembered change needs both the original and the new wording.');
    if (original === replacement) throw new BadRequest('The new wording is the same as the original.');
    const context = data.context == null ? null : String(data.context).trim().slice(0, QA_ORIGINAL_MAX) || null;
    const item = data.item == null ? null : String(data.item);
    if (item !== null && !QA_ITEM.test(item)) throw new BadRequest(`'${item}' is not a QA item.`);
    const commentId = data.commentId ?? null;
    if (commentId !== null && !Number.isInteger(commentId)) throw new BadRequest('commentId must be a comment id.');
    // The same change remembered twice (say from two comments) is one agreed change.
    if ((await app.db.qaMemory()).some((m) => m.original === original && m.replacement === replacement)) return memoryList();
    await app.db.addQaMemory({ original, replacement, context, item, comment_id: commentId, by: await whoAmI(req) });
    qaChanged('*');
    return memoryList();
  });
  f.delete('/api/qa/memory/:id(^\\d+$)', async (req: Req, reply) => {
    const row = await app.db.qaMemoryEntry(Number(req.params.id));
    if (!row) return reply.code(404).send({ error: 'No such remembered change.' });
    await app.db.deleteQaMemory(row.id);
    qaChanged('*');
    return memoryList();
  });

  // Each unit's own agreed date (subtitles ready for translation), set independently of every other unit's.
  f.put(`/api/module/:name(${MODULE})/plan/units/:unit(^U\\d{2}$)`, async (req: Req) => {
    const data = await readJson(req) as unknown as UnitPlanRequest;
    const d = data.deliveryDate;
    if (d !== null && d !== undefined && !/^\d{4}-\d{2}-\d{2}$/.test(d)) throw new BadRequest('deliveryDate must be YYYY-MM-DD or null.');
    await app.db.upsertUnitPlan(req.params.name, req.params.unit, d ?? null);
    return planFor(req.params.name);
  });

  // Not session-guarded (see the onRequest hook above) — token-guarded instead, since a
  // calendar client can't send a cookie. The token is a path segment, not a query string
  // (see the ICS_PATH comment), and a wrong or missing one looks like a 404, same as a
  // module that doesn't exist, so a guessed token can't confirm a module's name.
  f.get(`/api/module/:name(${MODULE})/plan/:token/calendar.ics`, async (req: Req, reply) => {
    const module = req.params.name;
    const row = await app.db.getPlan(module);
    const given = Buffer.from(String(req.params.token || ''));
    const expected = Buffer.from(row.ics_token);
    if (given.length !== expected.length || !timingSafeEqual(given, expected)) {
      return reply.code(404).send({ error: 'Not found.' });
    }
    const unitDates = await app.db.getUnitPlans(module);
    const status = await app.status.get();
    const topics = status ? moduleTopicsFor(status, module) : [];
    const plan = computeModulePlan(topics, unitDates);
    const SUMMARY = { scripts: 'Scripts ready', recording: 'Record', editing: 'Edit + subtitles' } as const;
    const events: IcsEvent[] = plan.tasks.filter((t) => t.deadline).map((t) => ({
      uid: `${module}-${t.unit}-${t.kind}@beacon-ui`,
      date: t.deadline as string,
      summary: `${SUMMARY[t.kind]}: ${module} ${t.unit}`,
      description: t.kind === 'scripts'
        ? `${plural(t.topics.length, 'script')} to write.`
        : t.kind === 'recording'
          ? `${plural(t.topics.length, 'topic')}, ~${fmtMinutes(t.estimatedMinutes)} total, in one session.`
          : `The editor: ${plural(t.topics.length, 'topic')} edited, subtitles exported and proofread, ready for translation.`,
    }));
    for (const u of plan.units) {
      // uid kept as -delivery so calendars that already subscribed update the event in place.
      if (u.deliveryDate) events.push({ uid: `${module}-${u.unit}-delivery@beacon-ui`, date: u.deliveryDate, summary: `Subtitles ready for translation: ${module} ${u.unit}` });
    }
    const ics = buildIcs(module, events);
    reply.header('Content-Type', 'text/calendar; charset=utf-8');
    reply.header('Content-Disposition', `inline; filename="${module}-plan.ics"`);
    return reply.send(ics);
  });

  f.post(`/api/module/:name(${MODULE})/plan/remind`, async (req: Req): Promise<ModulePlanRemindResponse> => {
    const module = req.params.name;
    const { ownerName, ownerEmail, plan } = await planFor(module);
    if (!ownerEmail) throw new BadRequest('Set an owner email before sending a reminder.');
    const upcoming = plan.tasks.filter((t) => t.deadline).slice(0, 5);
    const dated = plan.units.filter((u) => u.deliveryDate);
    const lines = [
      `Hi ${ownerName || 'there'},`, '',
      `Progress on ${module}: ${plan.topicsReady}/${plan.topicsTotal} ready for translation, ${plan.topicsRecorded}/${plan.topicsTotal} recorded, ${plan.topicsNotDrafted} not yet drafted.`,
      dated.length ? `Subtitles due ready for translation: ${dated.map((u) => `${u.unit} ${u.deliveryDate}`).join(', ')}.` : 'No subtitle deadlines agreed yet.', '',
      ...(upcoming.length ? ['Upcoming:', ...upcoming.map((t) => `- ${t.deadline}: ${t.kind === 'scripts' ? `write ${plural(t.topics.length, 'script')} for` : t.kind === 'recording' ? 'record' : 'editor: edit and subtitles for'} ${module} ${t.unit}`)] : []),
      '', `${app.auth.baseUrl}/#/module/${module}`,
    ];
    await app.auth.mailer.send(ownerEmail, `NUCS: progress on ${module}`, lines.join('\n'));
    return { ok: true, sentTo: ownerEmail };
  });

  f.get('/api/plans', async (): Promise<PlansSummaryResponse> => {
    const unitRows = await app.db.allUnitPlans();
    const modules = [...new Set(unitRows.map((r) => r.module))];
    const status = await app.status.get();
    const out: PlansSummaryResponse = {};
    for (const module of modules) {
      const unitDates: Record<string, string | null> = {};
      for (const r of unitRows) if (r.module === module) unitDates[r.unit] = r.delivery_date;
      const topics = status ? moduleTopicsFor(status, module) : [];
      const plan = computeModulePlan(topics, unitDates);
      out[module] = { onTrack: plan.onTrack, daysBehind: plan.daysBehind, units: plan.units, milestones: plan.milestones };
    }
    return out;
  });

  // -- jobs -----------------------------------------------------------------------------------
  f.get('/api/jobs', async (req: Req) => ({ jobs: await app.jobs.list(toInt(req.query.limit ?? '100', 'limit')) }));

  f.get('/api/jobs/:id(^\\d+$)', async (req: Req, reply) => {
    const job = await app.jobs.get(Number(req.params.id));
    return job ?? reply.code(404).send({ error: 'No such job.' });
  });

  f.post('/api/jobs', async (req, reply) => {
    const data = await readJson(req);
    const command = String(data.command ?? '');
    const args: JobArgs = { ...((data.args && typeof data.args === 'object' ? data.args : {}) as JobArgs) };
    for (const k of ['from', 'import', 'by', 'new', 'delete']) delete args[k];  // server-supplied only
    const targets = (Array.isArray(data.targets) ? data.targets : []).map((t) => app.targetRel(String(t)));
    const operator = await app.operator();
    if (command === 'review' || command === 'ack' || command === 'mark' || (command === 'cues' && (args.set || args.unset))) {
      args.by = operator || 'ui';
    }
    return reply.code(202).send(await app.submitJob(command, targets, args, operator));
  });

  f.post('/api/jobs/:id(^\\d+$)/cancel', async (req: Req, reply) => {
    const job = await app.jobs.cancel(Number(req.params.id));
    return job ?? reply.code(404).send({ error: 'No such job, or it has already finished.' });
  });

  // -- Claude: personal API tokens and the MCP endpoint (api-tokens.ts, mcp.ts) ---------------
  /** A job's "by": the signed-in person when there is one (always, through Claude), else the operator pref. */
  async function jobBy(req: FastifyRequest): Promise<string> {
    return (req as Who).email || (await app.operator());
  }
  /** A job label's source part, marked when the request came through Claude. */
  function viaLabel(req: FastifyRequest, source: string): string {
    return (req as Who).via === 'claude' ? `${source} via Claude` : source;
  }
  /** Token management is for a person in the app, never for Claude acting through a token. */
  function tokenOwner(req: FastifyRequest): string {
    const who = req as Who;
    if (who.via) throw new Forbidden('API tokens can only be managed from the NUCS app.');
    if (who.email) return who.email;
    if (testDisableAuth) return 'test@localhost';
    throw new Forbidden();
  }

  f.get('/api/tokens', async (req) => ({ tokens: await app.tokens.list(tokenOwner(req)) }));
  f.post('/api/tokens', async (req) => {
    const owner = tokenOwner(req);
    const data = await readJson(req);
    return app.tokens.create(owner, typeof data.name === 'string' ? data.name : '');
  });
  f.delete('/api/tokens/:id', async (req: Req, reply) => {
    const owner = tokenOwner(req);
    if (!(await app.tokens.revoke(req.params.id, owner, isAdmin(req)))) return reply.code(404).send({ error: 'No such token.' });
    return { ok: true };
  });
  // What the Connect Claude Desktop dialog shows: where /mcp is, and whether the extension was built.
  f.get('/api/mcp/info', async () => ({
    url: `${app.auth.baseUrl}/mcp`, extension: existsSync(EXTENSION_PATH),
  }));
  f.get('/api/mcp/extension', async (_req, reply) => {
    if (!existsSync(EXTENSION_PATH)) return reply.code(404).send({ error: 'The Claude Desktop extension has not been built on this server.' });
    reply.header('Content-Type', 'application/zip');
    reply.header('Content-Disposition', 'attachment; filename="nucs.mcpb"');
    return reply.send(createReadStream(EXTENSION_PATH));
  });
  registerMcpRoutes(f, internalSecret);

  // A path this process itself staged under dataDir/intake/ a moment ago (a paste, an
  // uploaded batch zip, or an uploaded assets zip) — never one the browser can point
  // anywhere else, since `assets`/`from` are passed straight to bcn as a filesystem path.
  function stagedIntakePath(p: string): string {
    const base = join(app.dataDir, 'intake') + sep;
    if (!p.startsWith(base)) throw new Forbidden();
    return p;
  }

  f.post('/api/intake', async (req, reply) => {
    const data = await readJson(req);
    const text = String(data.text ?? '');
    if (!text.trim()) throw new BadRequest('Paste some text first.');
    const d = join(app.dataDir, 'intake');
    mkdirSync(d, { recursive: true });
    const file = join(d, `${stamp()}.md`);
    writeFileSync(file, text, 'utf8');
    const target = app.targetRel(String(data.path || '.'));
    const args: JobArgs = { from: file, dry_run: Boolean(data.dry_run) };
    if (data.replace) args.replace = true;
    if (data.assets) args.assets = stagedIntakePath(String(data.assets));
    const job = await app.jobs.submit('intake', [target], args, `intake${args.dry_run ? ' (check only)' : ''} · ${viaLabel(req, 'paste')}`, await jobBy(req));
    return reply.code(202).send(job);
  });

  // A batch of real topic.md files from a content creator — a zip (bcn intake reads every
  // .md file inside and concatenates them, same as a multi-topic paste) rather than one
  // pasted blob. Written beside the paste files in dataDir/intake/, not the programme root:
  // like a paste, it's a transient input, not a programme artifact worth keeping around.
  f.post('/api/intake/upload', async (req: Req, reply) => {
    const name = (req.query.name ?? 'batch.zip').replace(/[^A-Za-z0-9._-]/g, '_');
    if (!name.toLowerCase().endsWith('.zip')) throw new BadRequest('Upload a .zip file.');
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    const d = join(app.dataDir, 'intake');
    mkdirSync(d, { recursive: true });
    const file = join(d, `${stamp()}-${name}`);
    await pipeline(req.body as IncomingMessage, createWriteStream(file));
    const target = app.targetRel(String(req.query.path || '.'));
    const args: JobArgs = { from: file, dry_run: req.query.dry_run === '1' };
    if (req.query.replace === '1') args.replace = true;
    if (req.query.assets) args.assets = stagedIntakePath(String(req.query.assets));
    const job = await app.jobs.submit('intake', [target], args, `intake${args.dry_run ? ' (check only)' : ''} · ${viaLabel(req, name)}`, await jobBy(req));
    return reply.code(202).send(job);
  });

  // A second, separate .zip of images, for a batch that ships its assets apart from the
  // (often flat-named) .md files rather than nested beside them. Staged the same way as
  // the main batch zip; its path is passed back to the browser, which includes it as
  // `assets` on the /api/intake or /api/intake/upload call that follows.
  f.post('/api/intake/assets-upload', async (req: Req, reply) => {
    const name = (req.query.name ?? 'assets.zip').replace(/[^A-Za-z0-9._-]/g, '_');
    if (!name.toLowerCase().endsWith('.zip')) throw new BadRequest('Upload a .zip file.');
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    const d = join(app.dataDir, 'intake');
    mkdirSync(d, { recursive: true });
    const file = join(d, `${stamp()}-${name}`);
    await pipeline(req.body as IncomingMessage, createWriteStream(file));
    return reply.code(201).send({ path: file });
  });

  // -- transfer: one screen for every export and import ---------------------------------------
  // An export runs through the generic /api/jobs endpoint (beacon.runJob('transfer', [scope],
  // { export: true, include, preset })) and the browser downloads the zip the job names; there
  // is no list of past exports (bcn prunes them). Upload and import need their own routes.
  f.post('/api/transfer/upload', { bodyLimit: TRANSFER_UPLOAD_MAX }, async (req: Req, reply) => {
    const name = (req.query.name ?? 'batch.zip').replace(/[^A-Za-z0-9._-]/g, '_');
    // Loose files (a translator's .zh.md sent one at a time, renamed in the browser if need be)
    // go into a shared batch folder, imported together as one; without a batch, only a .zip.
    const batch = req.query.batch ? String(req.query.batch).replace(/[^A-Za-z0-9._-]/g, '_') : null;
    if (!batch && !name.toLowerCase().endsWith('.zip')) throw new BadRequest('Upload a .zip file.');
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > TRANSFER_UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    const d = batch ? join(app.root, 'transfer', 'incoming', batch) : join(app.root, 'transfer', 'incoming');
    mkdirSync(d, { recursive: true });
    let dest = join(d, name);
    if (existsSync(dest)) dest = join(d, `${basename(name, extname(name))}-${Math.floor(Date.now() / 1000)}${extname(name)}`);
    const tmp = join(d, `.${basename(dest)}.partial`);
    await pipeline(req.body as IncomingMessage, createWriteStream(tmp));
    renameSync(tmp, dest);
    return reply.code(201).send({ path: relative(app.root, batch ? d : dest), file: relative(app.root, dest) });
  });

  f.post('/api/transfer/import', async (req, reply) => {
    const data = await readJson(req);
    const src = app.safePath(String(data.source ?? ''));
    const incoming = app.safePath('transfer/incoming');
    if (!src.startsWith(incoming + sep)) throw new Forbidden();
    // Aim the job at the narrowest existing part of the tree the files land in (--full is
    // always the whole programme), holding only what it writes there: the queue then makes it
    // wait just for jobs on those topics. An explicit path refuses anything outside it, so it
    // holds only the planned writes within that path.
    // A full backup (bcn recognises one by its contents) is always the whole programme, and
    // holds all of it.
    const plan = data.full ? { scope: '.', full: true } : await app.importScope(src);
    const target = plan.full ? '.' : data.path ? app.targetRel(String(data.path)) : plan.scope;
    const locks = plan.full ? undefined : plan.locks?.filter((l) => overlaps(l, target));
    const args: JobArgs = { import: src };
    if (data.dry_run) args.dry_run = true;
    if (data.full) args.full = true;
    if (data.init) args.init = true;
    if (data.replace) args.replace = true;
    const job = await app.jobs.submit('transfer', [target], args, `transfer import · ${basename(src)}`, await app.operator(),
      LOCAL, locks?.length ? locks : undefined);
    return reply.code(202).send(job);
  });

  // The editor's video and subtitles, for one topic, straight from the browser. The file is
  // named for the topic here, so the import's own naming rules always match it. It then goes
  // through bcn transfer --import like any other handover file: same scope check, same
  // refusal to overwrite, and the diff protection that a re-cut needs to opt out of with replace.
  const media = new MediaStore();
  const MEDIA_KINDS: Record<string, { suffix: string; ext: string }> = {
    master: { suffix: '', ext: 'mp4' }, en: { suffix: '', ext: 'srt' }, zh: { suffix: '.zh', ext: 'srt' },
    zh_md: { suffix: '.zh', ext: 'md' },
  };
  const IMAGE_EXT = /^(png|jpe?g|gif|svg|webp)$/;
  const IMAGE_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$/;
  f.post(`/api/topic/:id(${TOPIC})/media`, { bodyLimit: TRANSFER_UPLOAD_MAX }, async (req: Req, reply) => {
    const k = String(req.query.kind ?? '');
    // A translated slide image keeps its own name: that is how it finds the English image it
    // replaces (assets/fig/diagram.png <- diagram.png). It goes through the translation import
    // as a returned batch of one, in <topic_id>.images/, and becomes assets/…/<name>.zh.<ext>.
    if (k === 'zh_image') {
      if ((req as Who).via) throw new Forbidden('Only subtitle files can be uploaded through Claude.');
      const name = String(req.query.name ?? '');
      if (!IMAGE_NAME.test(name) || !IMAGE_EXT.test(name.split('.').pop()!.toLowerCase())) {
        throw new BadRequest('An image needs the same file name as the English one it replaces (a .png, .jpg, .gif, .svg or .webp).');
      }
      const n = Number(req.headers['content-length'] || 0);
      if (!(n > 0) || n > TRANSFER_UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
      const id = req.params.id;
      const incoming = join(app.root, 'transfer', 'incoming');
      mkdirSync(incoming, { recursive: true });
      const dir = mkdtempSync(join(incoming, `image-${stamp()}-`));  // several images can arrive in one second
      mkdirSync(join(dir, `${id}.images`));
      await pipeline(req.body as IncomingMessage, createWriteStream(join(dir, `${id}.images`, name)));
      const job = await app.jobs.submit('translation', [app.targetRel(id)], { import: dir },
        `translated image ${viaLabel(req, name)} · ${id}`, await jobBy(req));
      return reply.code(202).send(job);
    }
    const kind = Object.hasOwn(MEDIA_KINDS, k) ? MEDIA_KINDS[k] : undefined;
    if (!kind) throw new BadRequest('kind must be master, en, zh, zh_md or zh_image.');
    // Through Claude, subtitles only: video goes through the app.
    if ((req as Who).via && kind.ext !== 'srt') throw new Forbidden('Only subtitle files can be uploaded through Claude.');
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > TRANSFER_UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    const id = req.params.id;
    const dir = join(app.root, 'transfer', 'incoming', `media-${stamp()}`);
    mkdirSync(dir, { recursive: true });
    const file = join(dir, `${id}${kind.suffix}.${kind.ext}`);
    await pipeline(req.body as IncomingMessage, createWriteStream(file));
    // Translated slides go through the translation import, as a returned batch of one: it
    // places topic.zh.md and checks slide parity against the English, which is the check
    // that matters for a translation. (Uploading one replaces what is there; the browser
    // confirms first.)
    if (kind.ext === 'md') {
      const job = await app.jobs.submit('translation', [app.targetRel(id)], { import: dir },
        `translated slides ${viaLabel(req, basename(file))} · ${id}`, await jobBy(req));
      return reply.code(202).send(job);
    }
    const args: JobArgs = { import: file };
    if (req.query.replace === '1') args.replace = true;
    const job = await app.jobs.submit('transfer', [app.targetRel(id)], args, `media ${viaLabel(req, basename(file))} · ${id}`, await jobBy(req));
    return reply.code(202).send(job);
  });

  // Subtitle alignment: the editor's rough SRT (e.g. Premiere's export) corrected against the
  // topic's script by bcn subalign, the same aligner as the srt-script-align Claude skill. The
  // result is a draft in <topic>/build/align/; nothing is installed until it is accepted, which
  // goes through the same import (and the same refusal to replace a different SRT) as an upload.
  const SRT_MAX = 2 * 1024 * 1024;
  const alignDir = (id: string) => join(app.root, app.targetRel(id), 'build', 'align');
  type AlignReport = { script_sha256?: string; created?: string; [k: string]: unknown };
  function readAlignment(id: string): { report: AlignReport; srt: string; scriptChanged: boolean } | null {
    const dir = alignDir(id);
    if (!existsSync(join(dir, 'aligned.srt')) || !existsSync(join(dir, 'report.json'))) return null;
    const report = JSON.parse(readFileSync(join(dir, 'report.json'), 'utf8')) as AlignReport;
    const script = join(app.root, app.targetRel(id), 'topic.md');
    const scriptChanged = !existsSync(script) || sha256(readFileSync(script)) !== report.script_sha256;
    return { report, srt: readFileSync(join(dir, 'aligned.srt'), 'utf8').replace(/^\uFEFF/, ''), scriptChanged };
  }

  f.post(`/api/topic/:id(${TOPIC})/subtitles/align`, { bodyLimit: SRT_MAX }, async (req: Req) => {
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > SRT_MAX) throw new BadRequest('Upload is empty or too large to be a subtitle file.');
    const id = req.params.id;
    if (!existsSync(join(app.root, app.targetRel(id), 'topic.md'))) throw new BadRequest(`${id} has no script (topic.md) to align to.`);
    const d = mkdtempSync(join(app.dataDir, 'align-'));
    const file = join(d, `${id}.srt`);
    try {
      await pipeline(req.body as IncomingMessage, createWriteStream(file));
      const env = await app.bcn.query<AnyEnvelope>('subalign', [join(app.root, app.targetRel(id)), '--srt', file], 120_000);
      if (!env.ok) {
        const why = env.diagnostics.find((x) => x.level === 'error')?.message ?? 'The SRT could not be aligned.';
        throw new BadRequest(why);
      }
      return env.results[0];
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  });

  f.get(`/api/topic/:id(${TOPIC})/subtitles/aligned`, async (req: Req, reply) => {
    const a = readAlignment(req.params.id);
    if (!a) return reply.code(404).send({ error: `${req.params.id} has no aligned SRT waiting. Align the editor's SRT first.` });
    return { topic: req.params.id, script_changed: a.scriptChanged, report: a.report, srt: a.srt };
  });

  f.post(`/api/topic/:id(${TOPIC})/subtitles/accept`, async (req: Req, reply) => {
    const id = req.params.id;
    const a = readAlignment(id);
    if (!a) return reply.code(404).send({ error: `${id} has no aligned SRT waiting. Align the editor's SRT first.` });
    if (a.scriptChanged) throw new BadRequest(`${id}'s script has changed since the SRT was aligned. Align it again against the current script.`);
    const dir = join(app.root, 'transfer', 'incoming', `media-${stamp()}`);
    mkdirSync(dir, { recursive: true });
    const file = join(dir, `${id}.srt`);
    copyFileSync(join(alignDir(id), 'aligned.srt'), file);
    const args: JobArgs = { import: file };
    if (req.query.replace === '1') args.replace = true;
    const job = await app.jobs.submit('transfer', [app.targetRel(id)], args, `media ${viaLabel(req, 'aligned SRT')} · ${id}`, await jobBy(req));
    return reply.code(202).send(job);
  });

  // Slide diagrams: a topic's images, which are SVG diagrams with live text (and the words the
  // translator gets for each), and saving an SVG drawn to replace one of its PNG figures
  // (bcn diagram). The SVG arrives as text, never a path: it is written here, then bcn checks it.
  f.get(`/api/topic/:id(${TOPIC})/diagrams`, async (req: Req) => {
    const env = await app.bcn.query<AnyEnvelope>('diagram', [app.targetPath(app.targetRel(req.params.id))], 60_000);
    if (env.exit_code !== 0) throw new BadRequest(env.diagnostics.map((d) => d.message).join(' ') || 'bcn diagram failed.');
    return env.results[0];
  });
  f.post(`/api/topic/:id(${TOPIC})/diagram`, async (req: Req, reply) => {
    const id = req.params.id;
    const data = await readJson(req);
    const image = String(data.image ?? '');
    const svg = String(data.svg ?? '');
    if (!VALUE_ARGS.image.test(image)) throw new BadRequest('image must be the slide image the diagram replaces, under assets/ (e.g. assets/funnel.png).');
    if (!svg.trim()) throw new BadRequest('svg is empty.');
    const d = join(app.dataDir, 'diagrams');
    mkdirSync(d, { recursive: true });
    const file = join(d, `${stamp()}.svg`);
    writeFileSync(file, svg, 'utf8');
    const args: JobArgs = { image, from: file };
    if (data.replace === true) args.replace = true;
    const job = await app.jobs.submit('diagram', [app.targetRel(id)], args, `diagram ${viaLabel(req, image)} · ${id}`, await jobBy(req));
    return reply.code(202).send(job);
  });

  // Direct-to-S3 upload of a topic's master video. The browser PUTs each part to a presigned URL,
  // so the video never passes through this server; `complete` then queues `bcn media adopt`,
  // which checks the object and moves it into place (refusing to replace a master without
  // `replace`). 501 tells the browser object storage is off and to use the streaming route above.
  f.post(`/api/topic/:id(${TOPIC})/media/init`, async (req: Req, reply) => {
    if (!media.enabled) return reply.code(501).send({ error: 'Direct upload is not enabled.' });
    const data = await readJson(req);
    const bytes = Number(data.bytes);
    if (!(bytes > 0) || bytes > TRANSFER_UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    return media.startUpload('master.mp4', bytes);
  });
  f.post(`/api/topic/:id(${TOPIC})/media/complete`, async (req: Req, reply) => {
    if (!media.enabled) return reply.code(501).send({ error: 'Direct upload is not enabled.' });
    const data = await readJson(req);
    const key = String(data.key ?? ''), uploadId = String(data.upload_id ?? '');
    const parts = Array.isArray(data.parts) ? data.parts as { n: number; etag: string }[] : [];
    if (!uploadId || !parts.every((p) => Number.isInteger(p.n) && p.n > 0 && typeof p.etag === 'string' && p.etag)) throw new BadRequest('Bad upload parts.');
    await media.completeUpload(key, uploadId, parts);
    const id = req.params.id;
    const args: JobArgs = { action: 'adopt', upload_key: key };
    if (data.replace) args.replace = true;
    const job = await app.jobs.submit('media', [app.targetRel(id)], args, `media master.mp4 · ${id}`, await app.operator());
    return reply.code(202).send(job);
  });
  f.post(`/api/topic/:id(${TOPIC})/media/abort`, async (req: Req, reply) => {
    if (!media.enabled) return reply.code(501).send({ error: 'Direct upload is not enabled.' });
    const data = await readJson(req);
    await media.abortUpload(String(data.key ?? ''), String(data.upload_id ?? ''));
    return reply.code(204).send();
  });

  // -- backups (admin only) ------------------------------------------------------------------
  const backups = new Backups();
  const isAdmin = (req: Req) => testDisableAuth
    || ADMIN_EMAILS.has(String((req as FastifyRequest & { email?: string }).email ?? '').toLowerCase());
  const requireAdmin = (req: Req) => { if (!isAdmin(req)) throw new Forbidden('This is for administrators only.'); };

  // -- adding a module (admin only) ---------------------------------------------------------------
  // Creates the module's folder and renders its Claude Project pack (bcn project --new): the
  // instructions and templates the producer puts in the module leader's Project. No course map
  // is created; that is the Project's first output.
  f.post('/api/modules', async (req: Req, reply) => {
    requireAdmin(req);
    const data = await readJson(req);
    const code = String(data.code ?? '').trim().toUpperCase();
    if (!/^[A-Z]{2}\d{4}$/.test(code)) throw new BadRequest('A module code is two letters and four digits, e.g. KV7023.');
    const args: JobArgs = { new: code };
    const title = String(data.title ?? '').trim();
    if (title) args.title = title;
    if (data.units !== undefined && data.units !== null && data.units !== '') args.units = Number(data.units);
    // Targeted at the new module itself, not '.': a whole-programme job overlaps every other
    // job, so it would wait (and keep being overtaken) while anything else was running.
    return reply.code(202).send(await app.submitJob('project', [code], args, await app.operator()));
  });

  // -- remote runners ---------------------------------------------------------------------------
  registerRunnerRoutes(f, app, media, readJson, (req) => requireAdmin(req as Req));

  f.get('/api/admin/backups', async (req: Req) => {
    requireAdmin(req);
    return { enabled: backups.enabled, items: await backups.list() };
  });

  // Confirms which theme is actually resolved on this server and whether it's complete --
  // load_theme() validates everything that matters (the right files exist, the CSS declares
  // the right name), so this surfaces the exact same check bumpers/render would hit.
  f.get('/api/admin/theme', async (req: Req) => {
    requireAdmin(req);
    return app.bcn.query<BcnThemecheckEnvelope>('themecheck', [app.root], 15_000);
  });

  // programme.toml as plain text, for hand-editing until each setting has its own control.
  // A save is checked by bcn itself first (themecheck loads the config exactly as every job
  // does), so a syntax error or an unknown key is refused rather than breaking every job.
  // The hash guards against overwriting a change made since the editor loaded the file.
  const programmeToml = () => join(app.root, 'programme.toml');

  f.get('/api/admin/programme-toml', async (req: Req) => {
    requireAdmin(req);
    const text = readFileSync(programmeToml(), 'utf8');
    return { text, sha256: sha256(text) };
  });

  f.put('/api/admin/programme-toml', async (req: Req) => {
    requireAdmin(req);
    const data = await readJson(req);
    const text = data.text;
    if (typeof text !== 'string') throw new BadRequest('Send the file as text.');
    if (text.length > 256 * 1024) throw new BadRequest('programme.toml is too large.');
    if (sha256(readFileSync(programmeToml(), 'utf8')) !== data.sha256) {
      throw new BadRequest('programme.toml has changed since you opened it. Reload it and make your edit again.');
    }
    mkdirSync(app.dataDir, { recursive: true });
    const check = realpathSync(mkdtempSync(join(app.dataDir, '.programme-toml-')));
    try {
      writeFileSync(join(check, 'programme.toml'), text, 'utf8');
      const env = await app.bcn.query<BcnThemecheckEnvelope>('themecheck', [check], 15_000);
      const bad = (env.diagnostics || []).filter((d) => d.code === 'CONFIG_INVALID');
      if (bad.length) throw new BadRequest(`Not saved: ${bad.map((d) => d.message).join(' ')}`);
    } finally {
      rmSync(check, { recursive: true, force: true });
    }
    // Written beside the original and renamed over it, so a job never reads half a file.
    const tmp = join(app.root, `.programme.toml.${stamp()}.partial`);
    writeFileSync(tmp, text, 'utf8');
    renameSync(tmp, programmeToml());
    return { text, sha256: sha256(text) };
  });

  // The standard policy text bcn docpdf adds to the end of every assignment brief, in English
  // and (translated by hand) Mandarin. A missing file reads as empty. Saving it empty keeps an
  // empty file rather than deleting it, so its mtime still tells docpdf to reprint the briefs.
  // The same sha256 guard as programme.toml.
  const policyFile = (lang: unknown) => {
    if (lang !== 'en' && lang !== 'zh') throw new BadRequest('lang must be en or zh.');
    return join(app.root, lang === 'zh' ? 'assignment-policy.zh.md' : 'assignment-policy.md');
  };
  const readPolicy = (path: string) => (existsSync(path) ? readFileSync(path, 'utf8') : '');

  f.get('/api/admin/assignment-policy', async (req: Req) => {
    requireAdmin(req);
    const out: Record<string, { text: string; sha256: string; mtime: number | null }> = {};
    for (const lang of ['en', 'zh']) {
      const path = policyFile(lang);
      const text = readPolicy(path);
      out[lang] = { text, sha256: sha256(text), mtime: existsSync(path) ? statSync(path).mtimeMs : null };
    }
    return out;
  });

  f.put('/api/admin/assignment-policy', async (req: Req) => {
    requireAdmin(req);
    const data = await readJson(req);
    const path = policyFile(data.lang);
    const text = data.text;
    if (typeof text !== 'string') throw new BadRequest('Send the policy as text.');
    if (text.length > 256 * 1024) throw new BadRequest('The policy text is too large.');
    if (sha256(readPolicy(path)) !== data.sha256) {
      throw new BadRequest('The policy text has changed since you opened it. Reload it and make your edit again.');
    }
    const tmp = join(app.root, `.assignment-policy.${stamp()}.partial`);
    writeFileSync(tmp, text, 'utf8');
    renameSync(tmp, path);
    return { ok: true };
  });

  f.get('/api/admin/backups/download', async (req: Req, reply) => {
    requireAdmin(req);
    const key = String(req.query.key || '');
    const { body, bytes } = await backups.open(key);
    reply.header('Content-Length', bytes);
    reply.header('Content-Disposition', `attachment; filename="${basename(key)}"`);
    return reply.type('application/octet-stream').send(body);
  });

  // Restoring a full backup merges it into the live programme, exactly like importing a zip:
  // anything that already exists with different content is reported, not overwritten.
  f.post('/api/admin/backups/restore', async (req: Req, reply) => {
    requireAdmin(req);
    const data = await readJson(req);
    const key = String(data.key ?? '');
    if (!key.includes('/full/') || !key.endsWith('.zip')) throw new BadRequest('Only a full programme backup can be restored here.');
    const d = join(app.root, 'transfer', 'incoming');
    mkdirSync(d, { recursive: true });
    const name = basename(key);
    const dest = join(d, `restore-${stamp()}-${name}`);
    await backups.download(key, dest);
    const job = await app.jobs.submit('transfer', ['.'], { import: dest, full: true }, `restore backup · ${name}`, await app.operator());
    return reply.code(202).send(job);
  });

  // -- theme (drop in a whole custom theme as one zip; no form, no per-field editing) -------
  // Admin only, like the rest of the Admin page these are used from.
  // Fixed location and name: uploading always replaces the one themes/custom/ directory.
  // bcn's own load_theme() already prefers <root>/themes/<name>/ over the bundled theme
  // baked into the image (tooling/bcn/config.py), so nothing about theme *resolution*
  // needed to change — this only adds a way to get files there without disk access, and a
  // way to flip programme.toml's theme line without hand-editing it.
  const THEME_NAME = 'custom';
  const themeDir = () => join(app.root, 'themes', THEME_NAME);

  // Finds the [programme] section of programme.toml and returns its bounds, so the theme
  // line can be read or replaced without disturbing [sync] or any other section.
  function programmeSection(toml: string): { start: number; end: number } {
    const start = toml.search(/^\[programme\]/m);
    if (start === -1) throw new BadRequest('programme.toml has no [programme] section.');
    const nextSection = toml.slice(start + 1).search(/^\[/m);
    const end = nextSection === -1 ? toml.length : start + 1 + nextSection;
    return { start, end };
  }

  function currentThemeName(toml: string): string {
    const { start, end } = programmeSection(toml);
    const m = /^\s*theme\s*=\s*"(.*?)"\s*$/m.exec(toml.slice(start, end));
    return m ? m[1] : 'default';
  }

  f.get('/api/theme', async (req: Req) => {
    requireAdmin(req);
    const d = themeDir();
    const uploaded = existsSync(d) && statSync(d).isDirectory();
    const files = uploaded ? readdirSync(d).filter((n) => !n.startsWith('.')).sort() : [];
    const toml = readFileSync(join(app.root, 'programme.toml'), 'utf8');
    const active = currentThemeName(toml) === THEME_NAME;
    return { uploaded, active, files };
  });

  f.post('/api/theme/upload', async (req: Req, reply) => {
    requireAdmin(req);
    const n = Number(req.headers['content-length'] || 0);
    if (!(n > 0) || n > UPLOAD_MAX) throw new BadRequest('Upload is empty or too large.');
    // The temp zip and extract dir must be staged under app.root, not app.dataDir: the two
    // can be separate Docker volumes (separate devices), and the final rename into
    // themes/custom/ has to be an atomic same-device rename, not a cross-device copy.
    const themesDir = join(app.root, 'themes');
    mkdirSync(themesDir, { recursive: true });
    const zipPath = join(themesDir, `.upload-${stamp()}.zip`);
    await pipeline(req.body as IncomingMessage, createWriteStream(zipPath));
    const extractTo = join(themesDir, `.extract-${stamp()}`);
    try {
      try {
        await extractZip(zipPath, { dir: extractTo });
      } catch {
        throw new BadRequest('Not a valid zip file.');
      }
      const d = themeDir();
      if (existsSync(d)) rmSync(d, { recursive: true, force: true });
      renameSync(extractTo, d);
      const files = readdirSync(d).filter((n) => !n.startsWith('.')).sort();
      return reply.code(201).send({ files });
    } finally {
      try { unlinkSync(zipPath); } catch { /* fine */ }
      try { rmSync(extractTo, { recursive: true, force: true }); } catch { /* already moved, or never created */ }
    }
  });

  f.post('/api/theme/activate', async (req: Req, reply) => {
    requireAdmin(req);
    const data = await readJson(req);
    const active = Boolean(data.active);
    if (active && !existsSync(themeDir())) throw new BadRequest('Upload a theme before activating it.');
    const tomlPath = join(app.root, 'programme.toml');
    const toml = readFileSync(tomlPath, 'utf8');
    const name = active ? THEME_NAME : 'default';
    const lineRe = /^(\s*theme\s*=\s*)".*?"(\s*)$/m;
    const { start, end } = programmeSection(toml);
    const section = toml.slice(start, end);
    const updated = lineRe.test(section) ? section.replace(lineRe, `$1"${name}"$2`) : section.replace(/\n?$/, `\ntheme = "${name}"\n`);
    writeFileSync(tomlPath, toml.slice(0, start) + updated + toml.slice(end), 'utf8');
    return reply.send({ active });
  });

  // -- prefs ----------------------------------------------------------------------------------
  f.get('/api/prefs', async () => app.db.prefs());

  f.put('/api/prefs', async (req) => {
    const data = await readJson(req);
    if ('jobs' in data) data.jobs = clamp(toInt(data.jobs, 'jobs'), 1, 16);
    if ('parallel_jobs' in data) data.parallel_jobs = clamp(toInt(data.parallel_jobs, 'parallel_jobs'), 1, 8);
    if ('poll_seconds' in data) data.poll_seconds = clamp(toInt(data.poll_seconds, 'poll_seconds'), 5, 600);
    // Where jobs run is a server-wide setting: only an administrator changes it. Everyone
    // else's Settings page sends the whole prefs object back, so it is dropped, not refused.
    if (!isAdmin(req as Req)) { delete data.routing; delete data.routing_labels; }
    if ('routing' in data || 'routing_labels' in data) {
      const routing = (data.routing ?? {}) as Record<string, unknown>;
      const labels = (data.routing_labels ?? {}) as Record<string, unknown>;
      for (const [cmd, mode] of Object.entries(routing)) {
        if (!['local', 'remote', 'auto'].includes(String(mode))) throw new BadRequest(`'${cmd}' must run local, remote or auto.`);
        if (mode !== 'local' && !app.remoteCommands.includes(cmd)) throw new BadRequest(`'${cmd}' cannot run on a runner.`);
      }
      for (const [cmd, ls] of Object.entries(labels)) {
        if (!app.remoteCommands.includes(cmd) || !Array.isArray(ls) || ls.length > 20
          || !ls.every((l) => typeof l === 'string' && /^[a-z0-9][a-z0-9_-]{0,30}$/.test(l))) {
          throw new BadRequest(`The labels for '${cmd}' must be a list of short lowercase names.`);
        }
      }
    }
    return await app.db.setPrefs(data);
  });

  // -- live events ----------------------------------------------------------------------------
  f.get('/api/events', (req, reply) => {
    reply.hijack();
    const res = reply.raw;
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store', Connection: 'keep-alive' });
    res.write(`event: hello\ndata: ${pyJson({ status_version: app.status.version })}\n\n`);
    const off = app.bus.subscribe((ev) => {
      if (ev.type === 'job-wake') return;  // internal, for workers only: never sent to the browser
      if (res.writableLength > SSE_BACKLOG) { res.destroy(); return false; }
      res.write(`data: ${JSON.stringify(ev)}\n\n`);
    });
    const ping = setInterval(() => res.write(': ping\n\n'), PING_MS);
    streams.add(res);
    req.raw.on('close', () => { clearInterval(ping); off(); streams.delete(res); });
  });

  // -- files from the root --------------------------------------------------------------------
  f.get('/files/*', async (req: Req, reply) => {
    const rawPath = (req.raw.url || '').split('?')[0];
    const p = app.safePath(rawPath.slice('/files/'.length));
    const q = req.query;
    if (!existsSync(p) && extname(p).toLowerCase() === '.mp4') {
      // Video that lives in object storage: bcn leaves a pointer file where it would be.
      // Send the browser to a short-lived presigned URL; S3 then serves the Range requests.
      const ptr = MediaStore.readPointer(`${p}.s3.json`);
      if (ptr) {
        if (!media.enabled) return reply.code(503).send({ error: 'This video is in object storage, which is not configured on this server.' });
        const name = q.download ? (q.download === '1' ? basename(p) : String(q.download)) : undefined;
        return reply.header('Cache-Control', 'private, no-store').redirect(await media.presignGet(ptr.key, { filename: name }), 302);
      }
    }
    if (!existsSync(p) || !statSync(p).isFile()) return reply.code(404).send({ error: 'No such file.' });
    const ext = extname(p).toLowerCase();
    if (ext === '.srt' && q.format === 'vtt') {
      const text = (await readFile(p)).toString('utf8').replace(/^﻿/, '').replace(/\r\n/g, '\n');
      // offset=<seconds>: cues moved later by that much, to sit on a composed video's timeline
      // (its intro bumper) rather than the edit's. Used by QA; the SRT itself is never touched.
      const shift = q.offset === undefined ? 0 : Number(q.offset);
      if (!Number.isFinite(shift) || shift < 0 || shift > 3600) return reply.code(400).send({ error: 'offset must be a number of seconds.' });
      const vtt = 'WEBVTT\n\n' + text.replace(/(\d{2}):(\d{2}):(\d{2}),(\d{3})/g, (_m, h, mi, se, ms) => {
        if (!shift) return `${h}:${mi}:${se}.${ms}`;
        const t = Math.round((Number(h) * 3600 + Number(mi) * 60 + Number(se) + Number(ms) / 1000 + shift) * 1000);
        const pad = (n: number, w = 2) => String(n).padStart(w, '0');
        return `${pad(Math.floor(t / 3_600_000))}:${pad(Math.floor(t / 60_000) % 60)}:${pad(Math.floor(t / 1000) % 60)}.${pad(t % 1000, 3)}`;
      });
      return reply.type('text/vtt; charset=utf-8').send(vtt);
    }
    if (q.view && ['.md', '.txt', '.json', '.toml', '.csv', '.srt', '.vtt'].includes(ext)) {
      // For the in-app document viewer: always text, never a download.
      return reply.type('text/plain; charset=utf-8').send(await readFile(p));
    }
    const size = statSync(p).size;
    reply.header('Accept-Ranges', 'bytes');
    reply.header('Content-Type', mimeType(p));
    if (q.download) {
      // The browser's own `download` attribute on an <a> is only a fallback name: once the
      // response carries a Content-Disposition filename, that wins. So a caller wanting a
      // nicer name than the file's own (e.g. the module code instead of "course-map.pdf")
      // passes it here (?download=KV7016-map.pdf) rather than relying on the anchor alone.
      // `download=1` keeps the old behaviour of just using the file's real name.
      const name = q.download === '1' ? basename(p) : String(q.download).replace(/[\r\n"]/g, '');
      reply.header('Content-Disposition', `attachment; filename="${name}"`);
    }
    const m = /^bytes=(\d*)-(\d*)$/.exec(String(req.headers.range || ''));
    if (m && (m[1] || m[2])) {
      let start: number, end: number;
      if (m[1]) {
        start = Number(m[1]);
        end = m[2] ? Number(m[2]) : size - 1;
      } else {
        start = Math.max(0, size - Number(m[2]));
        end = size - 1;
      }
      end = Math.min(end, size - 1);
      if (start > end || start >= size) {
        return reply.code(416).header('Content-Range', `bytes */${size}`).type('text/plain').send('');
      }
      reply.code(206).header('Content-Range', `bytes ${start}-${end}/${size}`).header('Content-Length', String(end - start + 1));
      return reply.send(createReadStream(p, { start, end }));
    }
    reply.header('Content-Length', String(size));
    return reply.send(createReadStream(p));
  });

  // -- the app --------------------------------------------------------------------------------
  const root = staticDir ? resolve(staticDir) : null;
  const serveApp = async (req: FastifyRequest, reply: FastifyReply) => {
    const path = (req.raw.url || '/').split('?')[0];
    if (path.startsWith('/api/')) return reply.code(404).send({ error: 'Not found.' });
    if (!root || !existsSync(join(root, 'index.html'))) {
      return reply.type('text/html; charset=utf-8').send(
        '<!doctype html><title>NUCS</title><p>The NUCS app has not been built yet. Run <code>scripts/setup.sh</code>, or <code>npm run build</code> in <code>ui/</code>.</p>');
    }
    let rel = path.replace(/^\/+/, '');
    try { rel = decodeURIComponent(rel); } catch { /* use as is */ }
    let p = resolve(root, rel || 'index.html');
    if (!p.startsWith(root + sep) || !existsSync(p) || !statSync(p).isFile()) p = join(root, 'index.html');  // client-side routes
    // Built assets have hashed names and never change; the page itself must always be fresh.
    if (p.includes(`${sep}assets${sep}`)) reply.header('Cache-Control', 'public, max-age=31536000, immutable');
    return reply.type(withCharset(mimeType(p))).send(await readFile(p));
  };
  f.get('/', serveApp);
  f.get('/*', serveApp);

  return f;
}

