// The Claude Desktop extension end to end, run the way Claude Desktop runs it: as a local
// process spoken to over stdio, configured by environment and arguments, forwarding to a
// real backend's /mcp and uploading files from disk for import_from_disk.
// Needs DATABASE_URL like the contract suite (see harness.ts).
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type { ApiTokenCreated } from '@beacon/shared';
import { REPO, startBackend, type Backend } from './harness.js';

const ENTRY = join(REPO, 'ui', 'desktop-extension', 'src', 'index.ts');
let b: Backend;
let token: string;
let allowed: string;
let outside: string;
const clients: Client[] = [];

async function extension(tok: string, folders: string[]): Promise<Client> {
  const c = new Client({ name: 'claude-desktop-test', version: '0' });
  await c.connect(new StdioClientTransport({
    command: process.execPath, args: ['--import', 'tsx', ENTRY, ...folders],
    env: { ...process.env, NUCS_URL: b.url, NUCS_TOKEN: tok } as Record<string, string>,
    stderr: 'pipe',
  }));
  clients.push(c);
  return c;
}

const textOf = (r: unknown) => ((r as { content: unknown }).content as Array<{ type: string; text: string }>).map((c) => c.text).join('\n');

beforeAll(async () => {
  b = await startBackend({ worker: true });
  const r = await fetch(`${b.url}/api/tokens`, { method: 'POST', body: JSON.stringify({ name: 'extension test' }), headers: { 'Content-Type': 'application/json' } });
  token = (await r.json() as ApiTokenCreated).token;
  const base = realpathSync(mkdtempSync(join(tmpdir(), 'nucs-ext-')));
  allowed = join(base, 'inbox');
  outside = join(base, 'elsewhere');
  mkdirSync(join(allowed, 'KV7015-U01'), { recursive: true });
  mkdirSync(outside, { recursive: true });
  const topic = readFileSync(join(b.root, 'KV7015/U01/T01/topic.md'), 'utf8');
  // A developer's re-send, flat-named the way the assistant names files.
  writeFileSync(join(allowed, 'KV7015-U01', 'KV7015-U01-T01.md'), topic.replace('Topics are broad', 'Topics are rather broad'));
  writeFileSync(join(outside, 'KV7015-U01-T01.md'), topic);
}, 180_000);
afterAll(async () => {
  for (const c of clients) await c.close().catch(() => {});
  await b?.stop();
});

describe('Claude Desktop extension', () => {
  it("lists the server's tools and prompts plus import_from_disk", async () => {
    const c = await extension(token, [allowed]);
    const tools = (await c.listTools()).tools.map((t) => t.name);
    expect(tools).toEqual(expect.arrayContaining(['programme_overview', 'add_qa_comment', 'intake_check', 'import_from_disk']));
    expect((await c.listPrompts()).prompts.map((p) => p.name)).toContain('import_tutor_content');
    const overview = await c.callTool({ name: 'programme_overview', arguments: {} });
    expect(textOf(overview)).toContain('KV7015');
  });

  it('explains a bad token instead of failing obscurely', async () => {
    const c = await extension('nucs_wrong', [allowed]);
    await expect(c.listTools()).rejects.toThrow(/did not accept the API token/);
  });

  it('only reads inside the allowed folders', async () => {
    const c = await extension(token, [allowed]);
    const r = await c.callTool({ name: 'import_from_disk', arguments: { path: join(outside, 'KV7015-U01-T01.md') } });
    expect(r.isError).toBe(true);
    expect(textOf(r)).toMatch(/outside the folders NUCS may read/);
  });

  it('checks a folder from disk without writing, then refuses to overwrite without replace', async () => {
    const c = await extension(token, [allowed]);
    const stored = join(b.root, 'KV7015/U01/T01/topic.md');
    const before = readFileSync(stored, 'utf8');

    const checked = await c.callTool({ name: 'import_from_disk', arguments: { path: join(allowed, 'KV7015-U01') } });
    expect(checked.isError).toBeFalsy();
    const t = textOf(checked);
    expect(t).toContain('Checked (nothing written)');
    expect(t).toContain('exists_differs');
    expect(t).toContain('rather broad');
    expect(readFileSync(stored, 'utf8')).toBe(before);

    const imported = await c.callTool({ name: 'import_from_disk', arguments: { path: join(allowed, 'KV7015-U01'), check_only: false } });
    expect(textOf(imported)).toContain('exists_differs');
    expect(readFileSync(stored, 'utf8')).toBe(before);

    const jobs = await (await fetch(`${b.url}/api/jobs?limit=5`)).json() as { jobs: Array<{ label: string; by: string }> };
    expect(jobs.jobs.find((j) => j.label.includes('via Claude'))?.by).toBe('test@localhost');
  });

  it('replaces only when asked', async () => {
    const c = await extension(token, [allowed]);
    const r = await c.callTool({ name: 'import_from_disk', arguments: { path: join(allowed, 'KV7015-U01'), check_only: false, replace: true } });
    expect(r.isError).toBeFalsy();
    expect(readFileSync(join(b.root, 'KV7015/U01/T01/topic.md'), 'utf8')).toContain('rather broad');
  });

  it('imports translated slides as Mandarin, lang set to zh, never over the English', async () => {
    const c = await extension(token, [allowed]);
    const english = join(b.root, 'KV7015/U01/T01/topic.md');
    const before = readFileSync(english, 'utf8');
    // As translators return it: Chinese title, `lang: en` left as it was.
    mkdirSync(join(allowed, 'returned'), { recursive: true });
    writeFileSync(join(allowed, 'returned', 'KV7015-U01-T01.zh.md'), before.replace(/^title: .*$/m, 'title: 将主题转化为问题'));
    const path = join(allowed, 'returned');

    const checked = await c.callTool({ name: 'import_from_disk', arguments: { path, replace: true } });
    expect(textOf(checked)).toContain('Checked (nothing written)');
    expect(textOf(checked)).toMatch(/would_translate/);
    expect(textOf(checked)).not.toContain('exists_differs');
    expect(existsSync(join(b.root, 'KV7015/U01/T01/topic.zh.md'))).toBe(false);

    await c.callTool({ name: 'import_from_disk', arguments: { path, check_only: false, replace: true } });
    expect(readFileSync(join(b.root, 'KV7015/U01/T01/topic.zh.md'), 'utf8')).toMatch(/^lang: zh$/m);
    expect(readFileSync(english, 'utf8')).toBe(before);
  });
});

describe('upload_subtitles_from_disk', () => {
  it('uploads an SRT byte for byte, refusing to replace a different one until asked', async () => {
    const c = await extension(token, [allowed]);
    expect((await c.listTools()).tools.map((t) => t.name)).toContain('upload_subtitles_from_disk');
    const stored = join(b.root, 'KV7015/U01/T01/edit/master.srt');
    const before = readFileSync(stored);
    // As the skill writes it: BOM and CRLF, which must survive untouched.
    const corrected = Buffer.from('\uFEFF' + before.toString('utf8').replace(/^\uFEFF/, '').replace(/\r?\n/g, '\r\n').replace(/ the /, ' THE '), 'utf8');
    const file = join(allowed, 'KV7015-U01-T01_mp4.srt');
    writeFileSync(file, corrected);

    const refused = await c.callTool({ name: 'upload_subtitles_from_disk', arguments: { topic: 'KV7015-U01-T01', path: file } });
    expect(textOf(refused)).toContain('recorded SRT');
    expect(readFileSync(stored).equals(before)).toBe(true);

    const replaced = await c.callTool({ name: 'upload_subtitles_from_disk', arguments: { topic: 'KV7015-U01-T01', path: file, replace: true } });
    expect(replaced.isError).toBeFalsy();
    expect(readFileSync(stored).equals(corrected)).toBe(true);

    const bad = await c.callTool({ name: 'upload_subtitles_from_disk', arguments: { topic: 'KV7015-U01-T01', path: join(outside, 'KV7015-U01-T01.md') } });
    expect(bad.isError).toBe(true);
  });

  it('will not take video through a token', async () => {
    const r = await fetch(`${b.url}/api/topic/KV7015-U01-T01/media?kind=master`, {
      method: 'POST', body: 'x', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'video/mp4' } });
    expect(r.status).toBe(403);
  });
});

describe('align_subtitles_from_disk', () => {
  it("corrects the editor's SRT against NUCS's script as a draft, and installs it only when accepted", async () => {
    const c = await extension(token, [allowed]);
    expect((await c.listTools()).tools.map((t) => t.name)).toEqual(expect.arrayContaining(['align_subtitles_from_disk', 'accept_aligned_subtitles']));
    expect((await c.listPrompts()).prompts.map((p) => p.name)).toContain('align_subtitles');
    const stored = join(b.root, 'KV7015/U01/T01/edit/master.srt');
    const before = readFileSync(stored);
    // Premiere's rough export: right timings, speech-recognition text (lower case, no punctuation).
    const rough = before.toString('utf8').replace(/^\uFEFF/, '').split(/\r?\n\r?\n/).filter(Boolean)
      .map((blk) => { const ls = blk.split(/\r?\n/); return [ls[0], ls[1], ls.slice(2).join(' ').toLowerCase().replace(/[.,]/g, '')].join('\n'); })
      .join('\n\n') + '\n';
    const folder = join(allowed, 'premiere');
    mkdirSync(folder, { recursive: true });
    writeFileSync(join(folder, 'something-else.srt'), '1\n00:00:01,000 --> 00:00:02,000\nnot this one\n');
    writeFileSync(join(folder, 'KV7015-U01-T01_mp4.srt'), rough);

    const aligned = await c.callTool({ name: 'align_subtitles_from_disk', arguments: { topic: 'KV7015-U01-T01', path: folder } });
    expect(aligned.isError).toBeFalsy();
    const t = textOf(aligned);
    expect(t).toContain('KV7015-U01-T01_mp4.srt');  // the one named for the topic, not just the newest
    expect(t).toContain('cues_changed');
    expect(readFileSync(stored).equals(before)).toBe(true);  // a draft only

    const draft = await c.callTool({ name: 'get_aligned_subtitles', arguments: { topic: 'KV7015-U01-T01' } });
    const d = JSON.parse(textOf(draft)) as { script_changed: boolean; srt: string };
    expect(d.script_changed).toBe(false);
    expect(d.srt).toMatch(/[A-Z][^\n]*[.,]/);  // the script's capitals and punctuation are back

    const accepted = await c.callTool({ name: 'accept_aligned_subtitles', arguments: { topic: 'KV7015-U01-T01', replace: true } });
    expect(accepted.isError).toBeFalsy();
    expect(readFileSync(stored).equals(readFileSync(join(b.root, 'KV7015/U01/T01/build/align/aligned.srt')))).toBe(true);
  });

  it('refuses to accept a draft aligned against an older script', async () => {
    const c = await extension(token, [allowed]);
    const script = join(b.root, 'KV7015/U01/T01/topic.md');
    writeFileSync(script, readFileSync(script, 'utf8').replace('rather broad', 'very broad'));
    const r = await c.callTool({ name: 'accept_aligned_subtitles', arguments: { topic: 'KV7015-U01-T01', replace: true } });
    expect(r.isError).toBe(true);
    expect(textOf(r)).toMatch(/script has changed/);
  });
});

afterAll(() => { try { rmSync(join(allowed, '..'), { recursive: true, force: true }); } catch { /* fine */ } });
