<script setup lang="ts">
// Every export and import, on one screen. Export: pick a scope and tick what goes in the zip
// (or start from a preset, For translator or For backup), and the zip downloads straight
// away. Import: drop any zip or loose files: a content handover, a translator's return (with
// the translation checks: slide parity, subtitle timings, quiz parity, diagram words) or a
// full backup, which bcn recognises by its contents. The Topics tab is the per-topic grid.
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import type { JobSummary } from '@beacon/shared';
import { api, fileUrl } from '@/api';
import PageHeader from '@/components/PageHeader.vue';
import StateChip from '@/components/StateChip.vue';
import TopicFilesGrid from '@/components/TopicFilesGrid.vue';
import { confirm } from '@/composables/confirm';
import { plural } from '@/format';
import { useBeacon } from '@/stores/beacon';

defineProps<{ tab: 'batch' | 'topics' }>();
const beacon = useBeacon();

// -- what can go in a zip: mirrors tooling/bcn/handover.py's PARTS and PRESETS ---------------------
type Lang = 'en' | 'zh';
interface Part { id: string; group: string; label: string; help: string; langs?: Lang[]; rootOnly?: boolean }
const BOTH: Lang[] = ['en', 'zh'];
const PARTS: Part[] = [
  { id: 'script', group: 'Scripts', label: 'Script', help: 'topic.md, with the narration', langs: BOTH },
  { id: 'slides', group: 'Scripts', label: 'Slides only', help: 'the slide text without the narration, as <topic>.slides.md' },
  { id: 'slide_png', group: 'Rendered slides', label: 'Slide images', help: 'each rendered slide as a PNG', langs: BOTH },
  { id: 'deck_pdf', group: 'Rendered slides', label: 'Deck PDF', help: 'the rendered slides as one PDF', langs: BOTH },
  { id: 'handout', group: 'Rendered slides', label: 'Slides-and-narration PDF', help: 'each slide with what is said over it (English)' },
  { id: 'srt_reviewed', group: 'Subtitles', label: 'Reviewed English', help: 'the English SRT with the reviewed corrections: what the translator works from' },
  { id: 'srt_edit', group: 'Subtitles', label: 'Edit subtitles', help: 'edit/master.srt as it came from the editor (or translator)', langs: BOTH },
  { id: 'srt_delivery', group: 'Subtitles', label: 'Delivery subtitles', help: 'the SRT delivered with the finished video', langs: BOTH },
  { id: 'assets', group: 'Images', label: 'Originals', help: "every file in each topic's assets/ folder" },
  { id: 'assets_zh', group: 'Images', label: 'Mandarin versions', help: 'the translated images already in' },
  { id: 'images', group: 'Images', label: 'To translate', help: 'the images the slides show, in <topic>.images/, to translate or remake' },
  { id: 'diagrams', group: 'Images', label: 'Diagram words', help: 'the words of each SVG diagram, one numbered line per label, in <topic>.diagrams.md' },
  { id: 'video_edit', group: 'Video', label: 'Edited video', help: "edit/master.mp4, the editor's cut" },
  { id: 'video_final', group: 'Video', label: 'Finished video', help: 'the composed video, every layout', langs: BOTH },
  { id: 'coursemap', group: 'Module documents', label: 'Course map', help: 'course-map.md and the asset requests' },
  { id: 'readinglist', group: 'Module documents', label: 'Reading list', help: 'the published reading-list.md' },
  { id: 'assessments', group: 'Module documents', label: 'Assessments', help: 'assignment briefs and unit activities', langs: BOTH },
  { id: 'extras', group: 'Module documents', label: 'Additional documents', help: 'extra-<name>.md, module and unit', langs: BOTH },
  { id: 'qti', group: 'Module documents', label: 'Quiz packages', help: 'each unit quiz as a QTI package for the LMS' },
  { id: 'doc_pdf', group: 'Module documents', label: 'Document PDFs', help: 'the printed assessments, module map and reading list', langs: BOTH },
  { id: 'state', group: 'Backup', label: 'Pipeline state', help: 'step results, review and translation records, programme.toml and the custom theme', rootOnly: true },
];
const PRESETS: Record<'translator' | 'backup', string[]> = {
  translator: ['slides', 'handout', 'srt_reviewed', 'images', 'diagrams', 'assessments:en', 'extras:en'],
  backup: ['script', 'srt_edit', 'assets', 'assets_zh', 'video_edit', 'coursemap', 'readinglist', 'assessments', 'extras', 'state'],
};
const GROUPS = [...new Set(PARTS.map((p) => p.group))];
/** Every tick a part has: one per language, or just its id. */
const ticksOf = (p: Part) => (p.langs ? p.langs.map((l) => `${p.id}:${l}`) : [p.id]);
const expand = (token: string) => {
  const p = PARTS.find((x) => x.id === token.split(':')[0])!;
  return token.includes(':') || !p.langs ? [token] : ticksOf(p);
};

// -- export ----------------------------------------------------------------------------------------
const STORE = 'beacon-transfer-export';
const saved = (() => { try { return JSON.parse(localStorage.getItem(STORE) || 'null'); } catch { return null; } })();
const scope = ref<string>(saved?.scope ?? '');
const ticked = reactive(new Set<string>(saved?.ticked ?? PRESETS.translator.flatMap(expand)));
const nested = ref<boolean>(saved?.nested ?? false);
const advanced = ref(false);
const openGroups = reactive(new Set<string>());
const exporting = ref(false);
const exportWarnings = shallowRef<string[]>([]);
watch([scope, () => [...ticked], nested], () => {
  try { localStorage.setItem(STORE, JSON.stringify({ scope: scope.value, ticked: [...ticked], nested: nested.value })); } catch { /* fine */ }
});

const scopes = computed(() => [{ label: 'Whole programme', value: '.' }, ...Object.entries(beacon.status?.summary.modules || {}).sort()
  .flatMap(([m, info]) => [{ label: m, value: m }, ...info.units.map((u) => ({ label: `${m}/${u}`, value: `${m}/${u}` }))])]);
const isRoot = computed(() => scope.value === '.');
const usable = (p: Part) => !p.rootOnly || isRoot.value;

function applyPreset(name: 'translator' | 'backup') {
  ticked.clear();
  for (const t of PRESETS[name].flatMap(expand)) ticked.add(t);
  if (name === 'backup' && !isRoot.value) beacon.toast('Pipeline state only goes in a backup of the whole programme: pick Whole programme for a full backup.');
}
const presetMatch = computed(() => (['translator', 'backup'] as const).find((n) => {
  const want = new Set(PRESETS[n].flatMap(expand));
  return want.size === ticked.size && [...want].every((t) => ticked.has(t));
}) ?? null);

const partsIn = (g: string) => PARTS.filter((p) => p.group === g);
function groupState(g: string): boolean | null {
  const ticks = partsIn(g).filter(usable).flatMap(ticksOf);
  const n = ticks.filter((t) => ticked.has(t)).length;
  return n === 0 ? false : n === ticks.length ? true : null;
}
function setGroup(g: string, on: boolean) {
  for (const t of partsIn(g).filter(usable).flatMap(ticksOf)) { if (on) ticked.add(t); else ticked.delete(t); }
}
function partState(p: Part): boolean | null {
  const ticks = ticksOf(p);
  const n = ticks.filter((t) => ticked.has(t)).length;
  return n === 0 ? false : n === ticks.length ? true : null;
}
function setPart(p: Part, on: boolean) { for (const t of ticksOf(p)) { if (on) ticked.add(t); else ticked.delete(t); } }
function setLang(p: Part, l: Lang, on: boolean) { if (on) ticked.add(`${p.id}:${l}`); else ticked.delete(`${p.id}:${l}`); }

/** The request bcn takes: a part with both languages ticked is just its id. */
const include = computed(() => PARTS.filter(usable).flatMap((p) => {
  if (!p.langs) return ticked.has(p.id) ? [p.id] : [];
  const on = p.langs.filter((l) => ticked.has(`${p.id}:${l}`));
  return on.length === p.langs.length ? [p.id] : on.map((l) => `${p.id}:${l}`);
}));

// How many topics in scope have what a part would send, where status knows.
const topicsInScope = computed(() => (beacon.status?.results || [])
  .filter((r) => r.has_dir && (!scope.value || scope.value === '.' || r.path === scope.value || r.path.startsWith(`${scope.value}/`))));
const ARTIFACT_KEY: Record<string, (id: string) => string> = {
  srt_reviewed: (id) => `build/subtitles/${id}.en.srt`, handout: () => 'build/handout.en.pdf', video_edit: () => 'edit/master.mp4',
};
function countFor(p: Part): string | null {
  const key = ARTIFACT_KEY[p.id];
  const rows = topicsInScope.value;
  if (!key || !rows.length) return null;
  const n = rows.filter((r) => r.artifacts.some((a) => a.key === key(r.topic) && a.exists)).length;
  return `${n} of ${plural(rows.length, 'topic')}`;
}

async function doExport() {
  if (!scope.value || !include.value.length) return;
  exporting.value = true;
  exportWarnings.value = [];
  try {
    const job = await beacon.runJob('transfer', [scope.value], { export: true, include: include.value.join(','), nested: nested.value });
    const done = await beacon.awaitJob(job.id);
    const env = done.envelopes?.[0] as { ok: boolean; zip?: string; diagnostics: Array<{ level: string; message: string }> } | undefined;
    const errors = env?.diagnostics.filter((d) => d.level === 'error').map((d) => d.message) ?? [];
    exportWarnings.value = env?.diagnostics.filter((d) => d.level === 'warn').map((d) => d.message) ?? [];
    if (!env?.zip) { beacon.toast(errors.join(' ') || 'Nothing was exported.', true); return; }
    const a = document.createElement('a');
    a.href = fileUrl(env.zip, null, 'download=1');
    a.download = env.zip.split('/').pop() || 'export.zip';
    document.body.appendChild(a);
    a.click();
    a.remove();
    beacon.toast(exportWarnings.value.length ? `Exported, with ${plural(exportWarnings.value.length, 'warning')}: see below.` : 'Exported: the zip is downloading.');
  } catch (e) { beacon.toast((e as Error).message, true); }
  exporting.value = false;
}

// -- import ----------------------------------------------------------------------------------------
type Result = { topic: string; action?: string; path?: string | null; diff?: string; kind?: string; ok?: boolean;
  files?: Record<string, string>; images?: Record<string, string>; validate_ok?: boolean; subtitles_ok?: boolean };
interface ImportEnv { ok: boolean; results: Result[]; diagnostics: Array<{ level: string; code: string; message: string }>;
  return_to_translator?: Array<{ topic: string; message: string }>; ignored?: string[]; validated?: Array<{ topic: string; ok: boolean }> }

const LABEL: Record<string, string> = { written: 'written', unchanged: 'already identical', exists_differs: 'exists and differs: not written',
  unrecognized: 'unrecognised name: not placed', refused: 'outside scope: not placed', would_write: 'would be written',
  translated: 'translation placed', translated_with_problems: 'translation placed, with problems',
  would_translate: 'translation: would be placed', would_translate_with_problems: 'translation: has problems, would go back' };
const good = (r: Result) => ['written', 'unchanged', 'would_write', 'translated', 'would_translate'].includes(r.action || '');
const diffClass = (l: string) => (l.startsWith('+') && !l.startsWith('+++') ? 'add' : l.startsWith('-') && !l.startsWith('---') ? 'del' : l.startsWith('@@') ? 'hunk' : '');
// "KV7016/U01/T01/topic.md" or a translation's "KV7016-U01-T01" -> the topic page, when there is one.
function topicIdOf(r: Result): string | null {
  if (/^[A-Z]{2}\d{4}-U\d{2}-T\d{2}$/.test(r.topic)) return r.topic;
  const m = r.path ? /^([A-Z]{2}\d{4})\/(U\d{2})\/(T\d{2})\//.exec(r.path) : null;
  return m ? `${m[1]}-${m[2]}-${m[3]}` : null;
}

const replace = ref(false);
const importing = ref(false);
const over = ref(false);
const lastImport = shallowRef<{ name: string; env: ImportEnv | undefined } | null>(null);

// A loose file is imported under its own name when that is one bcn knows; one it doesn't (a
// translator's "chapter 3 chinese.md") waits here until you say which topic and kind it is.
const KNOWN = [/^[A-Z]{2}\d{4}-U\d{2}-T\d{2}\.zh\.(md|srt)$/, /^[A-Z]{2}\d{4}-U\d{2}-T\d{2}\.diagrams\.zh\.md$/,
  /^[A-Z]{2}\d{4}-(assignment-\d+|U\d{2}-activity|(U\d{2}-)?extra-[A-Za-z0-9_-]+)(\.zh)?\.md$/,
  /^[A-Z]{2}\d{4}-U\d{2}-T\d{2}(\.zh)?\.(md|srt|mp4)$/, /^[A-Z]{2}\d{4}-(course-map|reading-list|assets|asset-requests)\.md$/];
interface Pending { id: number; file: File; topic: string | null; kind: 'md' | 'srt' | 'diagrams'; custom: boolean; customName: string; known: boolean }
const pending = ref<Pending[]>([]);
let nextId = 0;

function addFiles(files: Iterable<File>) {
  for (const f of files) {
    if (f.name.toLowerCase().endsWith('.zip')) { void importZip(f); continue; }
    const known = KNOWN.some((rx) => rx.test(f.name));
    pending.value.push({ id: nextId++, file: f, topic: null, known, custom: known, customName: f.name,
      kind: f.name.toLowerCase().endsWith('.srt') ? 'srt' : f.name.toLowerCase().includes('.diagrams') ? 'diagrams' : 'md' });
  }
}
function onPick(e: Event) {
  const input = e.target as HTMLInputElement;
  over.value = false;
  if (input.files?.length) addFiles([...input.files]);
  input.value = '';   // so choosing the same file again still fires change
}
function targetName(p: Pending): string | null {
  if (p.custom) return p.customName.trim() || null;
  if (!p.topic) return null;
  return p.kind === 'diagrams' ? `${p.topic}.diagrams.zh.md` : `${p.topic}.zh.${p.kind}`;
}
const topicOptions = computed(() => [...(beacon.status?.results || [])]
  .map((r) => ({ label: r.title ? `${r.topic} — ${r.title}` : r.topic, value: r.topic }))
  .sort((a, b) => a.value.localeCompare(b.value)));
const pendingReady = computed(() => pending.value.length > 0 && pending.value.every((p) => !!targetName(p)));

/** Overwriting content that already differs is a real content-loss risk, so confirm first. */
async function confirmReplace(): Promise<boolean> {
  if (!replace.value) return true;
  return (await confirm({
    title: 'Replace files that already exist and differ?',
    lines: ['Anything already on disk with different content will be overwritten. This cannot be undone.'],
    ok: 'Replace', danger: true,
  })) === true;
}

async function runImport(source: string, name: string) {
  const job = await api<JobSummary>('/api/transfer/import', { body: { source, replace: replace.value } });
  beacon.trackJob(job);
  const done = await beacon.awaitJob(job.id);
  lastImport.value = { name, env: done.envelopes?.[0] as unknown as ImportEnv | undefined };
  await beacon.loadStatus().catch(() => undefined);
}

async function importZip(file: File) {
  if (!(await confirmReplace())) return;
  importing.value = true;
  try {
    const { path } = await api<{ path: string }>(`/api/transfer/upload?name=${encodeURIComponent(file.name)}`, { raw: file });
    await runImport(path, file.name);
  } catch (e) { beacon.toast((e as Error).message, true); }
  importing.value = false;
}

async function importPending() {
  if (!pendingReady.value || !(await confirmReplace())) return;
  const batch = `loose-${Date.now()}`;
  importing.value = true;
  try {
    let folder = '';
    for (const p of pending.value) {
      const res = await api<{ path: string }>(`/api/transfer/upload?name=${encodeURIComponent(targetName(p)!)}&batch=${encodeURIComponent(batch)}`,
        { raw: await p.file.arrayBuffer() });
      folder = res.path;
    }
    await runImport(folder, plural(pending.value.length, 'file'));
    pending.value = [];
  } catch (e) { beacon.toast((e as Error).message, true); }
  importing.value = false;
}

const message = computed(() => {
  const items = lastImport.value?.env?.return_to_translator || [];
  if (!items.length) return '';
  const byTopic = new Map<string, string[]>();
  for (const x of items) { if (!byTopic.has(x.topic)) byTopic.set(x.topic, []); byTopic.get(x.topic)!.push(x.message); }
  return ['The following returned files need correcting. Slide breaks must match the English exactly.', '',
    ...[...byTopic.entries()].flatMap(([t, ms]) => [`${t}:`, ...ms.map((m) => `  - ${m}`), ''])].join('\n');
});
const copy = () => navigator.clipboard.writeText(message.value).then(() => beacon.toast('Copied'));
</script>

<template>
  <q-page padding class="page-max">
    <q-tabs dense no-caps align="left" class="q-mb-md" active-color="primary" indicator-color="primary">
      <q-route-tab name="batch" to="/transfer" exact label="Export and import" />
      <q-route-tab name="topics" to="/transfer/topics" exact label="Topics" />
    </q-tabs>
    <template v-if="tab === 'topics'">
      <PageHeader title="Transfer" sub="Every topic in the programme. Drop the editor's video and subtitles, or the translated subtitles, slides, images and documents, on their row: each file is placed for that topic whatever it is called." />
      <TopicFilesGrid />
    </template>
    <template v-else>
      <PageHeader title="Transfer" sub="Export a zip with exactly what you tick, for the translator, a partner or a backup; import anything that comes back." />
      <div class="row q-col-gutter-md">
        <div class="col-12 col-md-7 q-gutter-y-md">
          <q-card flat bordered>
            <q-card-section class="text-subtitle1 text-weight-medium q-pb-none">Export</q-card-section>
            <q-card-section class="row items-center gap-sm">
              <q-select v-model="scope" dense outlined emit-value map-options :options="scopes" label="Module, unit or everything" style="min-width: 240px" />
              <q-btn-group outline>
                <q-btn outline no-caps :color="presetMatch === 'translator' ? 'primary' : 'grey-8'" icon="translate" label="For translator" @click="applyPreset('translator')" />
                <q-btn outline no-caps :color="presetMatch === 'backup' ? 'primary' : 'grey-8'" icon="backup" label="For backup" @click="applyPreset('backup')" />
              </q-btn-group>
            </q-card-section>
            <q-list dense class="q-px-sm">
              <template v-for="g in GROUPS" :key="g">
                <q-item dense class="group-row">
                  <q-item-section side>
                    <q-checkbox dense :model-value="groupState(g)" :disable="!partsIn(g).some(usable)" toggle-indeterminate
                      @update:model-value="() => setGroup(g, groupState(g) !== true)" :aria-label="`Include all ${g}`" />
                  </q-item-section>
                  <q-item-section class="cursor-pointer" @click="openGroups.has(g) ? openGroups.delete(g) : openGroups.add(g)">
                    <q-item-label class="text-weight-medium">{{ g }}</q-item-label>
                    <q-item-label caption>{{ partsIn(g).filter((p) => partState(p) !== false).map((p) => p.label).join(', ') || 'nothing' }}</q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <q-btn flat dense round size="sm" :icon="openGroups.has(g) ? 'expand_less' : 'expand_more'" :aria-label="`Show ${g} options`"
                      @click="openGroups.has(g) ? openGroups.delete(g) : openGroups.add(g)" />
                  </q-item-section>
                </q-item>
                <template v-if="openGroups.has(g)">
                  <q-item v-for="p in partsIn(g)" :key="p.id" dense class="part-row" :disable="!usable(p)">
                    <q-item-section side>
                      <q-checkbox dense :model-value="partState(p)" :disable="!usable(p)" toggle-indeterminate
                        @update:model-value="() => setPart(p, partState(p) !== true)" :aria-label="`Include ${p.label}`" />
                    </q-item-section>
                    <q-item-section>
                      <q-item-label>{{ p.label }}<span v-if="countFor(p)" class="text-caption text-grey-7 q-ml-sm">{{ countFor(p) }} have it</span></q-item-label>
                      <q-item-label caption>{{ p.help }}{{ p.rootOnly && !isRoot ? ' (whole programme only)' : '' }}</q-item-label>
                    </q-item-section>
                    <q-item-section v-if="p.langs" side class="row no-wrap items-center">
                      <div class="row no-wrap items-center gap-xs">
                        <q-checkbox v-for="l in p.langs" :key="l" dense :label="l.toUpperCase()" :model-value="ticked.has(`${p.id}:${l}`)"
                          @update:model-value="(v: boolean) => setLang(p, l, v)" />
                      </div>
                    </q-item-section>
                  </q-item>
                </template>
              </template>
            </q-list>
            <q-card-section class="row items-center gap-sm">
              <q-btn unelevated color="primary" no-caps icon="download" label="Export and download"
                :disable="!scope || !include.length || exporting" :loading="exporting" @click="doExport" />
              <span class="text-caption text-grey-7">{{ include.length ? `${plural(include.length, 'kind')} of file` : 'Nothing ticked' }}</span>
              <q-space />
              <q-toggle v-model="advanced" dense size="sm" label="Advanced" class="text-caption" />
            </q-card-section>
            <q-card-section v-if="advanced" class="q-pt-none">
              <q-toggle v-model="nested" dense label="Nested folder layout (U01/T01/topic.md) instead of flat names (KV7016-U01-T01.md)" />
            </q-card-section>
            <q-card-section v-if="exportWarnings.length" class="q-pt-none">
              <div class="text-subtitle2">The last export went without some things</div>
              <ul class="q-my-xs text-caption"><li v-for="(w, i) in exportWarnings" :key="i">{{ w }}</li></ul>
            </q-card-section>
          </q-card>
        </div>

        <div class="col-12 col-md-5 q-gutter-y-md">
          <q-card flat bordered>
            <q-card-section class="text-subtitle1 text-weight-medium q-pb-none">Import</q-card-section>
            <q-card-section>
              <div :class="['dropzone q-pa-lg text-center rounded-borders', { over }]">
                <q-spinner v-if="importing" size="md" color="primary" class="q-mb-sm" />
                <q-icon v-else name="upload_file" size="md" class="q-mb-sm" /><br>
                Drop a zip or loose files here, or click to choose: a handover, a translator's return or a full backup.
                <input type="file" multiple class="drop-input" accept=".zip,.md,.srt,.mp4,.png,.jpg,.jpeg,.svg,.webp,.gif"
                  aria-label="Import a zip or files" :disabled="importing"
                  @dragenter="over = true" @dragleave="over = false" @drop="over = false" @change="onPick">
              </div>
            </q-card-section>
            <q-card-section v-if="pending.length" class="q-gutter-y-sm">
              <div class="text-caption text-grey-7">
                Files with a name bcn knows go in as they are. For any other, pick the topic and what it is, or type the exact name.
              </div>
              <div v-for="p in pending" :key="p.id" class="row items-center q-col-gutter-sm q-mb-xs">
                <div class="col-3 text-caption text-mono ellipsis" :title="p.file.name">{{ p.file.name }}</div>
                <template v-if="!p.custom">
                  <q-select v-model="p.topic" dense outlined emit-value map-options :options="topicOptions" label="Topic" class="col-5" style="min-width: 160px" />
                  <q-btn-toggle v-model="p.kind" dense no-caps unelevated
                    :options="[{ label: '.zh.md', value: 'md' }, { label: '.zh.srt', value: 'srt' }, { label: 'diagram text', value: 'diagrams' }]" class="col-auto" />
                </template>
                <q-input v-else v-model="p.customName" dense outlined :label="p.known ? 'Name (recognised)' : 'Exact destination filename'" class="col-8" />
                <q-space />
                <q-btn flat dense round size="sm" :icon="p.custom ? 'list' : 'edit'" @click="p.custom = !p.custom"
                  :title="p.custom ? 'Pick a topic instead' : 'Type the exact filename instead'" />
                <q-btn flat dense round size="sm" icon="close" @click="pending = pending.filter((x) => x.id !== p.id)" title="Remove" />
              </div>
              <div class="row items-center gap-sm">
                <q-btn unelevated color="primary" no-caps :label="`Import ${plural(pending.length, 'file')}`" :disable="!pendingReady || importing"
                  :loading="importing" @click="importPending" />
                <q-btn flat no-caps label="Clear" :disable="importing" @click="pending = []" />
              </div>
            </q-card-section>
            <q-card-section class="row items-center q-pt-none">
              <q-checkbox v-model="replace" dense label="Replace files that already exist and differ">
                <q-tooltip max-width="320px">Normally a file already on disk with different content is left alone and the difference is shown instead. A translator's return always replaces the Mandarin it is for.</q-tooltip>
              </q-checkbox>
            </q-card-section>
          </q-card>

          <q-card v-if="lastImport?.env" flat bordered>
            <q-card-section class="row items-center gap-sm">
              <div class="text-subtitle1 text-weight-medium">Imported {{ lastImport.name }}</div>
              <StateChip :kind="lastImport.env.ok ? 'ok' : 'blocked'" :label="lastImport.env.ok ? 'all placed' : 'problems found'" />
            </q-card-section>
            <q-list separator>
              <q-item v-for="r in lastImport.env.results" :key="r.topic" class="column items-stretch">
                <div class="row items-center gap-sm">
                  <StateChip :kind="good(r) ? 'ok' : 'blocked'" :label="LABEL[r.action || ''] || r.action || ''" />
                  <router-link v-if="topicIdOf(r)" :to="`/topic/${topicIdOf(r)}`">{{ r.path || r.topic }}</router-link>
                  <span v-else class="text-mono">{{ r.path || r.topic }}</span>
                </div>
                <div v-if="r.kind === 'translation'" class="text-caption text-grey-7 q-mt-xs">
                  {{ Object.entries({ ...(r.files || {}), ...(r.images || {}) }).map(([k, v]) => `${k}: ${v}`).join(', ') }}
                  <template v-if="r.validate_ok !== undefined"> · slides {{ r.validate_ok ? 'match the English' : 'do not match the English' }}</template>
                  <template v-if="r.subtitles_ok !== undefined"> · subtitles {{ r.subtitles_ok ? 'ok' : 'have problems' }}</template>
                </div>
                <div v-if="r.diff" class="diff q-mt-sm"><div v-for="(l, i) in r.diff.split('\n')" :key="i" :class="diffClass(l)">{{ l || ' ' }}</div></div>
              </q-item>
            </q-list>
            <q-card-section v-if="lastImport.env.ignored?.length" class="text-caption text-grey-7">
              Left alone: {{ plural(lastImport.env.ignored.length, 'file') }} an export makes for people or sends for context
              (rendered slides, PDFs, the reviewed SRT, slides-only text).
            </q-card-section>
            <q-card-section v-if="lastImport.env.validated?.length" class="text-caption text-grey-7">
              Validated: {{ lastImport.env.validated.filter((v) => !v.ok).length }} of {{ plural(lastImport.env.validated.length, 'topic') }} with problems.
            </q-card-section>
            <q-card-section v-if="message" class="q-gutter-y-sm">
              <div class="text-subtitle2">Back to the translator, in one message</div>
              <q-input :model-value="message" type="textarea" outlined readonly input-style="height: 200px" />
              <q-btn outline no-caps icon="content_copy" label="Copy message" @click="copy" />
            </q-card-section>
          </q-card>
        </div>
      </div>
    </template>
  </q-page>
</template>

<style scoped>
.dropzone { position: relative; border: 2px dashed var(--line); }
.dropzone.over { border-color: var(--q-primary); background: rgba(25, 118, 210, 0.12); }
.dropzone:hover { border-color: var(--q-primary); }
/* The real file input over the whole zone: a click opens the picker, a drop lands on it. */
.drop-input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
.group-row { border-top: 1px solid var(--line); }
.part-row { padding-left: 36px; }
.diff { font-family: ui-monospace, monospace; font-size: 12px; white-space: pre-wrap; background: var(--q-dark-page, #f7f7f7); padding: 6px; border-radius: 4px; max-height: 260px; overflow: auto; }
.diff .add { color: #1a7f37; }
.diff .del { color: #cf222e; }
.diff .hunk { color: #8250df; }
</style>
