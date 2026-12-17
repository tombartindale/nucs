<script setup lang="ts">
// Module: units down, topics across, one split cell per topic (English | Mandarin).
// Stage is shown by position; colour marks only stale and blocked. Bulk actions live here,
// where the scope is visible, and say what they will do before they run.
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router';
import type { DocPdfInfo, JobSummary, LangState, ModulePlanResponse, StepState, TopicMark, TopicStatus } from '@beacon/shared';
import AssessmentsDialog from '@/components/AssessmentsDialog.vue';
import ClaudeProjectDialog from '@/components/ClaudeProjectDialog.vue';
import PageHeader from '@/components/PageHeader.vue';
import StagePips from '@/components/StagePips.vue';
import StateChip from '@/components/StateChip.vue';
import { api, ApiError, fileUrl } from '@/api';
import { confirm } from '@/composables/confirm';
import { fmtAgo, fmtMinutes, LANG_NAME, plural, STAGE_LABEL, STEP_HELP, topicPath } from '@/format';
import { bumperStatus, type DocGroup, imagesMissing, imagesNeeded, markDone, markImplied, type ModuleDoc, moduleDocs, textReturned, translated } from '@/progress';
import { useBeacon } from '@/stores/beacon';

const BULK = ['validate', 'render', 'script', 'bumpers', 'cues', 'subtitles', 'compose', 'package'];
const props = defineProps<{ module: string }>();
const route = useRoute();
const beacon = useBeacon();

const state = reactive({
  selected: new Set<string>(),
  lang: 'en' as 'en' | 'zh',    // language for bulk actions
  force: false,
  filter: { wait: '', stale: false, blocked: false },
});

// The Claude Project dialog; opened straight away when arriving from Add module (?project=1).
const projectOpen = ref(route.query.project === '1');

const env = computed(() => beacon.status);
const rows = computed(() => (env.value?.results || []).filter((r) => r.module === props.module));
const m = computed(() => env.value?.summary.modules[props.module]);
const docs = computed(() => moduleDocs(m.value, props.module));
const unitDocs = computed(() => docs.value.filter((d) => d.unit));
// A unit with only documents (an activity, a unit extra) and no topics yet still gets its block.
const units = computed(() => [...new Set([...rows.value.map((r) => r.unit), ...unitDocs.value.map((d) => d.unit!)])].sort());
const codes = computed(() => [...new Set(rows.value.map((r) => r.code))].sort());
const grid = computed(() => units.value.map((unit) => ({
  unit, topics: rows.value.filter((x) => x.unit === unit).sort((a, b) => a.code.localeCompare(b.code)),
  docs: unitDocs.value.filter((d) => d.unit === unit),
})));
const cols = computed(() => beacon.boot?.prefs.module_columns || { en: true, zh: true });
// Translated languages only: English is the source, shown as the three "awaiting" columns.
const langs = computed(() => (['zh'] as const).filter((l) => cols.value[l] !== false));

// What we wait for from outside: the draft script, the recording and its subtitles (English
// source files), then per language whether the translated copy has come back.
const AWAITING = [
  { key: 'script', label: 'Script', file: 'topic.md', help: 'Draft script (topic.md)' },
  { key: 'recording', label: 'Recording', file: 'edit/master.mp4', help: 'Recording (edit/master.mp4)' },
  { key: 'subtitles', label: 'Subtitles', file: 'edit/master.srt', help: 'Subtitles (edit/master.srt)' },
] as const;
type AwaitKey = typeof AWAITING[number]['key'];
function have(r: TopicStatus, key: AwaitKey) {
  const file = AWAITING.find((a) => a.key === key)!.file;
  if (key === 'script' && r.en.stage === 'planned') return false;
  return r.artifacts.some((a) => a.key === file && a.exists);
}
// Filmed and edited are ticked by hand (bcn mark, kept in review.json) so we can see where
// production is up to before the editor uploads anything. Each implies the one before it,
// and a recording on disk implies both, so an implied mark shows ticked but can't be changed.
const MARKS = [
  { key: 'filmed', label: 'Filmed', todo: 'Tick once the recording session has happened' },
  { key: 'edited', label: 'Edited', todo: 'Tick once the edit is done, before it is uploaded' },
] as const;
const markTip = (r: TopicStatus, m: typeof MARKS[number]) => {
  const by = r.marks[m.key];
  return markImplied(r, m.key) ?? (by ? `Marked ${m.key} by ${by.by} ${fmtAgo(by.at)}` : m.todo);
};
const marksDone = computed(() => Object.fromEntries(MARKS.map((m) => [m.key, rows.value.filter((r) => markDone(r, m.key)).length])) as Record<TopicMark, number>);
function toggleMark(r: TopicStatus, key: TopicMark, on: boolean) {
  beacon.runJob('mark', [r.path], on ? { mark: key } : { mark: key, clear: true });
}

// The default-layout compose output to show on the module grid: whichever file the step's
// own last run actually wrote (steps.compose.draft, same flag TopicActions.vue reads — a
// draft run writes build/draft.mp4, a delivered one writes build/composed.mp4; they're
// separate files, not one file with a mode flag, so which artifact to point the player at
// follows from which run was most recent, not from which files happen to exist).
function composeOutput(r: TopicStatus, lang: 'en' | 'zh') {
  const st = r[lang].steps.compose;
  if (!st?.exists) return null;
  const kind = st.draft ? 'draft' : 'composed';
  const art = r.artifacts.find((a) => a.kind === kind && a.lang === lang && a.exists);
  if (!art) return null;
  return { path: art.path, mtime: art.mtime, draft: !!st.draft, stale: st.fresh === false };
}
const videoDialog = reactive({ open: false, title: '', src: '', draft: false });
function openComposeVideo(r: TopicStatus, lang: 'en' | 'zh') {
  const out = composeOutput(r, lang);
  if (!out) return;
  videoDialog.src = fileUrl(out.path, out.mtime);
  videoDialog.title = `${r.code} · ${LANG_NAME[lang]}${out.draft ? ' · draft' : ''}`;
  videoDialog.draft = out.draft;
  videoDialog.open = true;
}
function issue(l: LangState): 'error' | 'warn' | null {
  return l.blocked || l.diagnostics.error ? 'error' : l.diagnostics.warn ? 'warn' : null;
}
// The draft script's own findings: validate's, not those of cues, subtitles or compose.
function scriptIssue(l: LangState): 'error' | 'warn' | null {
  const c = l.steps.validate?.counts;
  return !c ? null : c.error || l.blockers.some((b) => b.step === 'validate') ? 'error' : c.warn ? 'warn' : null;
}
const scriptTip = (l: LangState) => { const c = l.steps.validate?.counts; return [c?.error ? plural(c.error, 'error') : '', c?.warn ? plural(c.warn, 'warning') : ''].filter(Boolean).join('\n'); };
const issueTip = (l: LangState) => [...l.blockers.map((b) => b.message),
  l.diagnostics.error ? plural(l.diagnostics.error, 'error') : '', l.diagnostics.warn ? plural(l.diagnostics.warn, 'warning') : ''].filter(Boolean).join('\n');
const waitingOn = computed(() => Object.fromEntries(AWAITING.map((a) => [a.key, rows.value.filter((r) => !have(r, a.key)).length])) as Record<AwaitKey, number>);
const waitingTrans = computed(() => Object.fromEntries(langs.value.map((l) => [l, rows.value.filter((r) => !translated(r, l)).length])) as Record<string, number>);
// Pipeline steps between the awaited inputs and delivery. The compact view collapses them to
// one icon that only appears when a step has failed or gone stale; the detailed view shows each.
const DETAIL_KEY = 'beacon.moduleDetail';
const detail = ref((() => { try { return localStorage.getItem(DETAIL_KEY) === '1'; } catch { return false; } })());
watch(detail, (v) => { try { localStorage.setItem(DETAIL_KEY, v ? '1' : '0'); } catch { /* private window: fine */ } });
const stepKeys = (lang: 'en' | 'zh') => [...new Set(rows.value.flatMap((r) => Object.keys(r[lang].steps)))];
const STEP_ICON = {
  ok: ['check', 'positive'], failed: ['error', 'negative'], stale: ['update', 'warning'], draft: ['edit_note', 'warning'], none: ['remove', 'grey-5'],
} as const;
// A step that refused because something earlier is missing has ok=false but is only waiting
// (the server leaves it out of the blockers), so "failed" means a real finding from that step.
function stepStatus(s: StepState | undefined, step?: string, l?: LangState): keyof typeof STEP_ICON {
  if (!s || !s.exists) return 'none';
  if (s.ok === false) return l && step && l.blockers.some((b) => b.step === step) ? 'failed' : 'none';
  if (s.fresh === false) return 'stale';
  if (s.draft) return 'draft';
  return 'ok';
}
const STEP_WORD = { ok: 'up to date', failed: 'failed', stale: 'out of date (inputs changed since it ran)', draft: 'draft only, not delivered', none: "not run yet, or waiting on an earlier step" };
const stepTip = (name: string, s: StepState | undefined, step?: string, l?: LangState) =>
  `${name}: ${STEP_WORD[stepStatus(s, step, l)]}${s?.time ? `\nran ${fmtAgo(s.time)}` : ''}`;
// Bumpers isn't a pipeline step on the backend (no StepState, same as TopicActions.vue's own
// 'bumpers' kind) — it's a tool derived from the bumper_card/bumper artifacts themselves, so it
// never appears in stepKeys(). Spliced into the detail column list right before 'compose'
// (which draws on it), the one place it actually sits in the pipeline. bumperStatus
// (progress.ts) is the topic page's rule too, so a size not made yet shows here as well.
const BUMPER_WORD = { ok: 'made', stale: 'out of date (newer script than the bumpers, or a layout size not made yet)', none: 'not made yet (optional; compose can also run with --no-bumpers)' };
const bumperTip = (name: string, r: TopicStatus, lang: 'en' | 'zh') => `${name}: ${BUMPER_WORD[bumperStatus(r, lang)]}`;
function detailCols(lang: 'en' | 'zh') {
  const keys = stepKeys(lang);
  const out = [...keys];
  const i = out.indexOf('compose');
  out.splice(i === -1 ? out.length : i, 0, 'bumpers');
  return out;
}
// Steps with a problem (failed or stale), for the compact view's single icon.
function stepIssues(l: LangState) {
  return Object.entries(l.steps).map(([k, s]) => [k, stepStatus(s, k, l)] as const).filter(([, st]) => st === 'failed' || st === 'stale');
}
const pipelineTip = (r: TopicStatus) => [['en', r.en] as const, ...langs.value.map((l) => [l, r[l]] as const)]
  .flatMap(([l, st]) => stepIssues(st).map(([k, v]) => `${l.toUpperCase()} ${k}: ${v === 'failed' ? 'failed' : 'out of date'}`)).join('\n');
const pipelineSeverity = (r: TopicStatus) => [r.en, ...langs.value.map((l) => r[l])]
  .flatMap(stepIssues).some(([, v]) => v === 'failed') ? 'failed' : pipelineTip(r) ? 'stale' : null;
// Breadcrumbs from a topic link here with ?unit=U01: scroll that unit's heading into view.
const focusUnit = ref('');
watch([() => route.query.unit, () => units.value.length], async ([u]) => {
  if (typeof u !== 'string' || !units.value.includes(u)) return;
  await nextTick();
  focusUnit.value = u;
  // After the router's own scroll reset and the first paint of the table.
  setTimeout(() => document.querySelector(`[data-unit="${u}"]`)?.scrollIntoView({ block: 'start' }), 150);
}, { immediate: true });
const unitPlan = (unit: string) => plan.value?.plan.units.find((u) => u.unit === unit);
const waitOptions = computed(() => [{ label: 'anything', value: '' },
  ...AWAITING.map((a) => ({ label: `waiting on ${a.label.toLowerCase()}`, value: a.key })),
  ...MARKS.map((m) => ({ label: `not yet ${m.key}`, value: m.key })),
  ...langs.value.map((l) => ({ label: `waiting on ${LANG_NAME[l]}`, value: l }))]);

function matches(r: TopicStatus) {
  const f = state.filter, sides = [r.en, ...langs.value.map((l) => r[l])];
  if (f.wait === 'filmed' || f.wait === 'edited') { if (markDone(r, f.wait)) return false; }
  else if (f.wait && (f.wait in waitingOn.value ? have(r, f.wait as AwaitKey) : translated(r, f.wait as 'zh'))) return false;
  if (f.stale && !sides.some((s) => s.stale)) return false;
  if (f.blocked && !sides.some((s) => s.blocked)) return false;
  return true;
}
const visible = computed(() => rows.value.filter(matches));
const nSelected = computed(() => [...state.selected].filter((id) => rows.value.some((r) => r.topic === id)).length);

function toggle(id: string, on: boolean) {
  if (on) state.selected.add(id); else state.selected.delete(id);
}
// Whole-module and whole-unit selection, whatever the filters show (only topics with a folder
// can be run, so only those are selected).
const selectable = (rs: TopicStatus[]) => rs.filter((r) => r.has_dir);
function selectAll(rs: TopicStatus[], on: boolean) {
  for (const r of selectable(rs)) toggle(r.topic, on);
}
const allSelected = (rs: TopicStatus[]) => selectable(rs).length > 0 && selectable(rs).every((r) => state.selected.has(r.topic));
const someSelected = (rs: TopicStatus[]) => !allSelected(rs) && selectable(rs).some((r) => state.selected.has(r.topic));
function cellClick(e: MouseEvent, r: TopicStatus) {
  if (e.metaKey || e.shiftKey || e.ctrlKey) { e.preventDefault(); toggle(r.topic, !state.selected.has(r.topic)); }
}
const isCloud = (r: TopicStatus) => r.hydration === 'cloud' || r.hydration === 'partial';
const halfTip = (s: LangState, lang: string) => [`${lang.toUpperCase()}: ${STAGE_LABEL[s.stage]}`,
  s.stale ? `stale (${s.stale_steps.join(', ')})` : '', s.blocked ? `blocked: ${s.blockers.map((b) => b.code).join(', ')}` : '',
  s.next ? `next: ${s.next}` : ''].filter(Boolean).join('\n');

// Collapse a selection to the widest directories it fully covers, so bcn can run them with --jobs.
function targetsFor(ids: Set<string>) {
  const onDisk = rows.value.filter((r) => r.has_dir);
  const byUnit = new Map<string, string[]>();
  for (const r of onDisk) { if (!byUnit.has(r.unit)) byUnit.set(r.unit, []); byUnit.get(r.unit)!.push(r.topic); }
  const all = [...byUnit.entries()];
  if (all.every(([, ts]) => ts.every((t) => ids.has(t))) && ids.size === onDisk.length) return [props.module];
  const out: string[] = [];
  for (const [u, ts] of all) {
    const picked = ts.filter((t) => ids.has(t));
    if (!picked.length) continue;
    if (picked.length === ts.length) out.push(`${props.module}/${u}`);
    else out.push(...picked.map(topicPath));
  }
  return out;
}

async function bulk(command: string) {
  const ids = new Set([...state.selected].filter((id) => rows.value.find((r) => r.topic === id && r.has_dir)));
  if (!ids.size) return;
  const targets = targetsFor(ids);
  const lang = ['cues', 'script'].includes(command) ? 'en' : state.lang;  // English only
  const force = state.force;
  const cli = `bcn ${command}${lang === 'zh' ? ' --lang zh' : ''}${force ? ' --force' : ''}`;
  const ok = await confirm({
    title: `Run ${command} on ${plural(ids.size, 'topic')}?`,
    lines: [
      { text: `This runs ${cli} on ${plural(ids.size, 'topic')} (${command === 'cues' ? 'English; Mandarin inherits cues' : LANG_NAME[state.lang]}), as ${plural(targets.length, 'invocation')}:`, strong: cli },
      { text: targets.join('  '), mono: true },
      // subtitles always re-runs its checks; it rewrites a file only when the content changes.
      command === 'subtitles' ? 'Every selected topic is checked again; a subtitle file is only rewritten when its content changes.'
        : force ? 'Force rebuilds topics whose outputs are already current.' : 'Topics whose outputs are already current are skipped.',
      ...(command === 'compose' ? ['This makes the final, full-quality video with its intro and outro (not a draft). A topic whose slides or bumpers are out of date is refused: run render and bumpers first.'] : []),
    ],
  });
  if (ok) await beacon.runJob(command, targets, force ? { lang, force: true } : { lang });
}

const quizzes = computed(() => (m.value?.documents || []).filter((d) => d.quiz));
async function exportQuizzes() {
  const n = quizzes.value.length;
  const ok = await confirm({
    title: `Export ${plural(n, 'quiz', 'quizzes')} for the LMS?`,
    lines: [
      { text: `This runs bcn qti ${props.module}, writing one QTI 2.1 package per unit quiz to ${props.module}/build/qti/.`, strong: `bcn qti ${props.module}` },
      'Quizzes whose package is already current are skipped. A quiz with errors gets no package.',
    ],
  });
  if (ok) await beacon.runJob('qti', [props.module], {});
}

async function exportModuleMapPdf() {
  const job = await beacon.runJob('coursemap', [props.module], {});
  const result = await beacon.awaitJob(job.id);
  if (result.state === 'done') beacon.toast('Module map PDF ready.');
  else beacon.toast('The module map PDF could not be made; see Jobs.', true);
}

// The reading list is two documents, in two steps. First bcn readinglist extracts every
// unit's Reading paragraph from the module map into build/reading-list.md, for someone to
// check and correct by hand. The corrected copy is then uploaded as the module's published
// reading list, <module>/reading-list.md: a module document like any other (bcn docedit
// saves it, keeping the replaced version in .history/, and bcn sync carries it).
async function exportReadingList() {
  const job = await beacon.runJob('readinglist', [props.module], {});
  const result = await beacon.awaitJob(job.id);
  if (result.state === 'done') beacon.toast('Reading list extracted for checking.');
  else beacon.toast('The reading list could not be extracted; see Jobs.', true);
}

// Printed with the same template as the assignment briefs and activities (bcn docpdf, which
// also brings any of those that are out of date up to date while it's at it).
async function exportReadingListPdf() {
  const job = await beacon.runJob('docpdf', [props.module], {});
  const result = await beacon.awaitJob(job.id);
  if (result.state === 'done') beacon.toast('Reading list PDF ready.');
  else beacon.toast('The reading list PDF could not be made; see Jobs.', true);
}

const publishedReadingList = computed(() => (m.value?.documents || []).find((d) => d.path === `${props.module}/reading-list.md`));
const readingListMenu = ref(false);
const publishingReadingList = ref(false);
function onReadingListPicked(ev: Event) {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';  // so choosing the same file again still fires change
  readingListMenu.value = false;
  void uploadPublishedReadingList(file);
}
async function uploadPublishedReadingList(file: File | undefined) {
  const doc = publishedReadingList.value;
  if (!file || !doc) return;
  if (doc.exists && !(await confirm({
    title: `Replace the published reading list for ${props.module}?`,
    lines: [`This replaces ${doc.path} with ${file.name}. The current version is kept in a .history folder next to it.`],
    ok: 'Replace', danger: true,
  }))) return;
  publishingReadingList.value = true;
  try {
    const text = await file.text();
    const job = await api<JobSummary>(`/api/moddoc/save?path=${encodeURIComponent(doc.path)}`, { body: { text, overwrite: true } });
    beacon.trackJob(job);
    const result = await beacon.awaitJob(job.id);
    if (result.state === 'done') beacon.toast('Published reading list saved.');
    else beacon.toast('The published reading list could not be saved; see Jobs.', true);
  } catch (e) {
    beacon.toast((e as Error).message, true);
  } finally {
    publishingReadingList.value = false;
  }
}

// Additional documents (extra-<name>.md in the module or a unit): only translated, never
// checked or delivered, so all there is to show is whether each translation is in.
const extras = computed(() => m.value?.extras ?? []);
const zhPath = (path: string) => path.replace(/\.md$/, '.zh.md');
const fileName = (path: string) => path.split('/').slice(1).join('-');

// The student-facing module overview: bcn overview drafts it from the module map as an
// additional document, extra-module-overview.md, so it goes out for translation like any
// other. It is edited by hand once it is there, so replacing it asks first (the replaced
// version is kept in .history/).
const overviewPath = computed(() => `${props.module}/extra-module-overview.md`);
const overviewExists = computed(() => extras.value.some((x) => x.path === overviewPath.value));
async function draftOverview() {
  if (overviewExists.value && !(await confirm({
    title: `Replace the module overview for ${props.module}?`,
    lines: [
      `This replaces ${overviewPath.value} with a fresh draft from the module map, losing any edits made to it. The current version is kept in a .history folder next to it.`,
      'If it has been translated, the Mandarin is then marked out of date.',
    ],
    ok: 'Replace', danger: true,
  }))) return;
  const job = await beacon.runJob('overview', [props.module], overviewExists.value ? { force: true } : {});
  const result = await beacon.awaitJob(job.id);
  if (result.state === 'done') beacon.toast(`Module overview drafted as ${overviewPath.value}.`);
  else beacon.toast('The module overview could not be drafted; see Jobs.', true);
}


// The module's documents, in the same table as the topics. A unit's own (its activity and any
// extra-<name>.md in the unit folder) sit in that unit's block after its videos; the module-wide
// ones come before the units, one group each for the module map and reading list, the assessment
// briefs and the additional documents, each heading carrying that group's actions. Each row
// shows the English (its checks), the Mandarin (in, out of date or waited for) and the PDFs,
// in the columns the topics use for script, translation and composed video.
// The module map and reading list rows show even before they exist: the reading list's menu
// is how it is first extracted and published.
const mapRows = computed<ModuleDoc[]>(() => [
  ...(moduleMap.value ? [{ path: moduleMap.value.path, label: 'Module map', group: 'map' as const, unit: null, en: moduleMap.value,
    zh: null, translatable: false, translated: false, stale: false }] : []),
  ...(publishedReadingList.value ? [{ path: publishedReadingList.value.path, label: 'Reading list', group: 'map' as const, unit: null,
    en: publishedReadingList.value, zh: null, translatable: false, translated: false, stale: false }] : []),
]);
const DOC_GROUPS: Array<{ key: DocGroup; label: string; icon: string }> = [
  { key: 'map', label: 'Module map & reading list', icon: 'map' },
  { key: 'assessment', label: 'Assessments', icon: 'assignment' },
  { key: 'extra', label: 'Additional documents', icon: 'description' },
];
const docGroups = computed(() => DOC_GROUPS.map((g) => {
  const items = g.key === 'map' ? mapRows.value : docs.value.filter((d) => d.group === g.key && !d.unit);
  const tr = items.filter((d) => d.translatable);
  return { ...g, items, translatable: tr.length, translated: tr.filter((d) => d.translated).length, stale: tr.filter((d) => d.stale).length };
// A group shows when it has rows, or when its heading can make the first one.
}).filter((g) => g.items.length || g.key === 'assessment' || (g.key === 'extra' && moduleMap.value?.exists)));
const docName = (d: ModuleDoc) => d.path.split('/').slice(1).join('/');
// Within its unit's block a unit document needs no unit in its name.
const docLabel = (d: ModuleDoc) => d.group === 'activity' ? 'Activity' : d.unit ? d.path.split('/').pop()! : d.label;
// Every block of the table in order: the module-wide document groups, then the units (videos,
// then that unit's documents).
const sections = computed(() => [
  ...docGroups.value.map((g) => ({ ...g, kind: 'docs' as const, group: g.key, key: `docs-${g.key}`, unit: '', topics: [] as TopicStatus[] })),
  ...grid.value.map((g) => ({ kind: 'unit' as const, key: g.unit, unit: g.unit, topics: g.topics, items: g.docs })),
]);
const isReadingList = (d: ModuleDoc) => d.path === `${props.module}/reading-list.md`;
const docExists = (d: ModuleDoc) => d.group === 'extra' || !!d.en?.exists;
function docEnglish(d: ModuleDoc): { icon: string; color: string; tip: string } {
  if (!docExists(d)) return { icon: 'hourglass_empty', color: 'grey-6', tip: isReadingList(d) ? 'Not published yet' : 'Not written yet' };
  const e = d.en;
  if (e?.errors) return { icon: 'error', color: 'negative', tip: `English: ${plural(e.errors, 'error')}${e.warnings ? `, ${plural(e.warnings, 'warning')}` : ''}` };
  if (e?.warnings) return { icon: 'warning', color: 'warning', tip: `English: ${plural(e.warnings, 'warning')}` };
  return { icon: 'check_circle', color: 'positive', tip: d.en ? 'English in, no problems found' : 'English in' };
}
function docMandarin(d: ModuleDoc): { icon: string; color: string; tip: string } | null {
  if (!d.translatable) return null;
  if (!d.translated) return { icon: 'hourglass_empty', color: 'grey-6', tip: 'Waiting for the Mandarin' };
  if (d.stale) return { icon: 'update', color: 'warning', tip: 'Mandarin out of date: the English changed after it was translated' };
  if (d.zh?.errors) return { icon: 'error', color: 'negative', tip: `Mandarin: ${plural(d.zh.errors, 'error')}` };
  if (d.zh?.warnings) return { icon: 'warning', color: 'warning', tip: `Mandarin: ${plural(d.zh.warnings, 'warning')}` };
  return { icon: 'check_circle', color: 'positive', tip: 'Mandarin in the system' };
}
function pdfCell(pdf: DocPdfInfo | null | undefined, lang: 'en' | 'zh'): { icon: string; color: string; tip: string; href: string | null } | null {
  if (!pdf) return null;
  const name = `${LANG_NAME[lang]} PDF`;
  if (!pdf.exists) return { icon: 'remove', color: 'grey-5', tip: `${name}: not made yet`, href: null };
  return { icon: 'picture_as_pdf', color: pdf.stale ? 'warning' : 'positive', tip: `${name}${pdf.stale ? ': out of date' : ''} · click to download`,
    href: fileUrl(pdf.path, null, `download=${props.module}-${pdf.path.split('/').pop()}`) };
}
// The show filters, for a document: the waits on scripts, filming and recordings are about
// videos, so a document is dimmed by them; the others ask the same question of it.
function docMatches(d: ModuleDoc) {
  const f = state.filter;
  if (f.wait && f.wait !== 'zh') return false;
  if (f.wait === 'zh' && !(d.translatable && (!d.translated || d.stale))) return false;
  if (f.stale && !(d.stale || d.en?.pdf?.stale || d.zh?.pdf?.stale || d.en?.quiz?.stale)) return false;
  if (f.blocked && !(d.en?.errors || d.zh?.errors)) return false;
  return true;
}

const briefsNeedPdfs = computed(() => docs.value.some((d) => d.group === 'assessment' && [d.en, d.zh].some((x) => x?.pdf && (!x.pdf.exists || x.pdf.stale))));
const makingPdfs = ref(false);
async function makeBriefPdfs() {
  makingPdfs.value = true;
  try {
    const job = await beacon.runJob('docpdf', [props.module], {});
    const done = await beacon.awaitJob(job.id);
    if (done.state === 'done') beacon.toast('PDFs made.');
    else beacon.toast('Some PDFs could not be made; see Jobs.', true);
  } finally {
    makingPdfs.value = false;
  }
}

const assessmentsOpen = ref(route.query.assessments === '1');

// The module map, the main module-wide document; assets.md is listed by status but unused.
// reading-list.md is handled with the reading list's two steps (see exportReadingList).
const moduleMap = computed(() => (m.value?.documents || []).find((d) => d.path.endsWith('/course-map.md')));

// Delivery planning: fetched directly, not via the polled status store — it only changes
// on a manual edit (set a unit's date/owner) and doesn't need SSE-driven refresh. Each unit's
// date is when its English subtitles must be in the system, ready for translation.
const MILESTONE_LABEL: Record<string, string> = {
  briefs_done: 'Briefs done', recorded: 'Recorded', ready: 'Ready for translation', translated: 'Translated', published: 'Published',
};
const TASK_LABEL: Record<string, string> = {
  scripts: 'Write scripts', recording: 'Record (one session)', editing: 'Editor: edit + subtitles',
};
const plan = ref<ModulePlanResponse | null>(null);
const planForm = reactive({ ownerName: '', ownerEmail: '' });
const planSaving = ref(false);
const reminding = ref(false);
// One date input per unit, keyed by unit code — each unit's delivery date is agreed and
// saved independently of every other unit's (see planning.ts).
const unitDateForm = reactive<Record<string, string>>({});
const savingUnit = ref<string | null>(null);

function syncPlanForm() {
  if (!plan.value) return;
  planForm.ownerName = plan.value.ownerName;
  planForm.ownerEmail = plan.value.ownerEmail;
  for (const key of Object.keys(unitDateForm)) delete unitDateForm[key];
  for (const u of plan.value.plan.units) unitDateForm[u.unit] = u.deliveryDate ?? '';
}
async function loadPlan() {
  plan.value = await api<ModulePlanResponse>(`/api/module/${props.module}/plan`);
  syncPlanForm();
  notes.draft = plan.value.notes;
  notes.base = plan.value.notesUpdated;
}

// Production notes: free text about the process, saved whole. `base` is the save the draft
// started from; if someone else has saved since, the server refuses (409) and sends theirs.
const notes = reactive({ draft: '', base: null as string | null, saving: false, conflict: '' });
const notesDirty = computed(() => !!plan.value && notes.draft !== plan.value.notes);
async function saveNotes() {
  notes.saving = true;
  try {
    plan.value = await api<ModulePlanResponse>(`/api/module/${props.module}/notes`, {
      method: 'PUT', body: { notes: notes.draft, expectUpdated: notes.base },
    });
    notes.base = plan.value.notesUpdated;
    notes.conflict = '';
    beacon.toast('Production notes saved.');
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) {
      // Keep the draft; show theirs alongside so it can be merged by hand, then saved over it.
      plan.value = await api<ModulePlanResponse>(`/api/module/${props.module}/plan`);
      notes.conflict = plan.value.notes;
      notes.base = plan.value.notesUpdated;
    }
    beacon.toast((e as Error).message, true);
  } finally {
    notes.saving = false;
  }
}
function discardNotes() {
  if (!plan.value) return;
  notes.draft = plan.value.notes;
  notes.conflict = '';
}
async function leaveNotes() {
  if (!notesDirty.value) return true;
  return await confirm({ title: 'Production notes are not saved', lines: ['Leaving now loses your changes.'], ok: 'Leave without saving', danger: true }) === true;
}
onBeforeRouteLeave(leaveNotes);
onBeforeRouteUpdate(leaveNotes);
const onUnload = (e: BeforeUnloadEvent) => { if (notesDirty.value) e.preventDefault(); };
window.addEventListener('beforeunload', onUnload);
onBeforeUnmount(() => window.removeEventListener('beforeunload', onUnload));
onMounted(loadPlan);
watch(() => props.module, loadPlan);

async function savePlan() {
  planSaving.value = true;
  try {
    plan.value = await api<ModulePlanResponse>(`/api/module/${props.module}/plan`, {
      method: 'PUT',
      body: { ownerName: planForm.ownerName, ownerEmail: planForm.ownerEmail },
    });
    beacon.toast('Delivery plan saved.');
  } catch (e) {
    beacon.toast((e as Error).message, true);
  } finally {
    planSaving.value = false;
  }
}

async function saveUnitDate(unit: string) {
  savingUnit.value = unit;
  try {
    plan.value = await api<ModulePlanResponse>(`/api/module/${props.module}/plan/units/${unit}`, {
      method: 'PUT',
      body: { deliveryDate: unitDateForm[unit] || null },
    });
    syncPlanForm();
    beacon.toast(`${unit} delivery date saved.`);
  } catch (e) {
    beacon.toast((e as Error).message, true);
  } finally {
    savingUnit.value = null;
  }
}

// The browser's own calendar-picker glyph can't be reliably sized or vertically centred
// to match a Quasar append icon (it's rendered deep in the UA's own shadow DOM, not ours
// to lay out) — so it's hidden via CSS below, and this opens the same native picker from
// a Quasar-rendered prepend icon instead, which Quasar lays out identically to the save
// button on the other side.
function openDatePicker(ev: MouseEvent) {
  const input = (ev.currentTarget as HTMLElement).closest('.q-field')?.querySelector('input[type="date"]') as HTMLInputElement | null;
  input?.showPicker?.();
}

const webcalUrl = computed(() => plan.value ? plan.value.icsUrl.replace(/^https?:\/\//, 'webcal://') : '');
async function copyIcsLink(url: string) {
  try {
    await navigator.clipboard.writeText(url);
    beacon.toast('Calendar link copied.');
  } catch {
    beacon.toast('Could not copy to clipboard.', true);
  }
}

async function sendReminder() {
  reminding.value = true;
  try {
    const res = await api<{ ok: true; sentTo: string }>(`/api/module/${props.module}/plan/remind`, { method: 'POST' });
    beacon.toast(`Reminder sent to ${res.sentTo}.`);
  } catch (e) {
    beacon.toast((e as Error).message, true);
  } finally {
    reminding.value = false;
  }
}
</script>

<template>
  <q-page padding class="page-max">
    <div v-if="!env" class="text-grey-7 q-pa-lg">Reading the programme…</div>
    <div v-else-if="!m" class="text-grey-7 q-pa-lg">No module {{ module }}.</div>
    <template v-else>
      <PageHeader :title="`${module}${m.title ? ' · ' + m.title : ''}`" :crumbs="[{ label: 'Programme', to: '/' }, { label: module }]"
        :sub="`${m.topics} topics · waiting on ${waitingOn.script} scripts · ${waitingOn.recording} recordings · ${waitingOn.subtitles} subtitles`">
        <!-- Icon buttons beside the title; the counts are badges. Blocked and stale switch on
             the table's own filter for them. -->
        <q-btn v-if="m.blocked" flat round dense icon="block" color="negative" :aria-label="`${m.blocked} blocked`" @click="state.filter.blocked = true">
          <q-badge color="negative" floating>{{ m.blocked }}</q-badge>
          <q-tooltip>{{ m.blocked }} blocked · click to show only those</q-tooltip>
        </q-btn>
        <q-btn v-if="m.stale" flat round dense icon="update" color="warning" :aria-label="`${m.stale} stale`" @click="state.filter.stale = true">
          <q-badge color="warning" text-color="black" floating>{{ m.stale }}</q-badge>
          <q-tooltip>{{ m.stale }} stale · click to show only those</q-tooltip>
        </q-btn>
        <q-btn v-if="m.cloud" flat round dense icon="cloud" :aria-label="`${m.cloud} cloud-only`">
          <q-badge color="grey-7" floating>{{ m.cloud }}</q-badge>
          <q-tooltip>{{ m.cloud }} topics with cloud-only files</q-tooltip>
        </q-btn>
        <q-btn flat round dense icon="smart_toy" aria-label="Claude Project" @click="projectOpen = true">
          <q-badge v-if="m.claude_project?.stale" color="warning" floating>!</q-badge>
          <q-tooltip>Claude Project: the instructions and templates for the module leader's Project{{ m.claude_project?.stale ? ' (out of date)' : '' }}</q-tooltip>
        </q-btn>
        <q-btn flat round dense icon="fact_check" aria-label="Run QA on module" @click="beacon.runJob('qa', [module], {})">
          <q-tooltip>Run QA on module</q-tooltip>
        </q-btn>
      </PageHeader>
      <ClaudeProjectDialog v-model="projectOpen" :module="module" />
      <AssessmentsDialog v-model="assessmentsOpen" :module="module" />

      <q-expansion-item v-if="plan" icon="event" label="Delivery planning" class="q-mb-md planning-card"
        :header-class="plan.plan.onTrack === false ? 'text-negative' : undefined">
        <template #header>
          <q-item-section avatar><q-icon name="event" /></q-item-section>
          <q-item-section>
            <q-item-label>Delivery planning</q-item-label>
            <q-item-label caption>
              {{ plan.plan.units.some((u) => u.deliveryDate) ? `${plan.plan.units.filter((u) => u.deliveryDate).length} of ${plan.plan.units.length} units dated` : 'No subtitle deadlines agreed yet' }}
              <span v-if="plan.ownerName || plan.ownerEmail"> · {{ plan.ownerName }}{{ plan.ownerName && plan.ownerEmail ? ' · ' : '' }}{{ plan.ownerEmail }}</span>
            </q-item-label>
          </q-item-section>
          <q-item-section v-if="plan.plan.onTrack !== null" side>
            <StateChip :kind="plan.plan.onTrack ? 'ok' : 'blocked'"
              :label="plan.plan.onTrack ? 'on track' : `${plural(plan.plan.daysBehind, 'day')} behind`" />
          </q-item-section>
        </template>
        <q-card flat bordered>
          <!-- Each unit's date is agreed independently — production runs one unit
               at a time, so there's no single module-wide date to infer the rest from. -->
          <q-card-section>
            <div class="text-caption text-grey-7 q-mb-sm">
              Each date is when that unit's English subtitles must be in the system, ready for translation.
              Working back (Mon–Fri): the editor's day before it, the recording session before that, scripts before that.
            </div>
            <div class="row q-col-gutter-md">
              <div v-for="u in plan.plan.units" :key="u.unit" class="col-12 col-sm-6 col-md-4">
                <q-input v-model="unitDateForm[u.unit]" type="date" dense outlined class="unit-date-input"
                  :label="`${u.unit}${m.unit_titles?.[u.unit] ? ' — ' + m.unit_titles[u.unit] : ''}`">
                  <template v-slot:prepend>
                    <q-icon name="event" size="20px" class="cursor-pointer" @click="openDatePicker" />
                  </template>
                  <template v-slot:append>
                    <q-btn flat dense round size="sm" icon="save" color="primary"
                      :loading="savingUnit === u.unit" @click="saveUnitDate(u.unit)">
                      <q-tooltip>Save the date this unit's subtitles must be ready for translation</q-tooltip>
                    </q-btn>
                  </template>
                </q-input>
                <div class="text-caption q-mt-xs" style="min-height: 18px"
                  :class="u.onTrack === false ? 'text-negative' : 'text-positive'">
                  {{ u.onTrack === null ? '' : (u.onTrack ? 'On track' : `${plural(u.daysBehind, 'day')} behind`) }}
                </div>
              </div>
            </div>
          </q-card-section>
          <q-separator />
          <q-card-section class="row items-end gap-md">
            <q-input v-model="planForm.ownerName" dense outlined label="Responsible — name" style="max-width: 220px" />
            <q-input v-model="planForm.ownerEmail" dense outlined label="Responsible — email" style="max-width: 260px" />
            <q-btn color="primary" no-caps label="Save" :loading="planSaving" @click="savePlan" />
          </q-card-section>
          <q-separator />

          <!-- Milestone strip: the producer's headline view, five module-wide checkpoints. -->
          <q-card-section>
            <div class="row q-col-gutter-md">
              <div v-for="ms in plan.plan.milestones" :key="ms.kind" class="col-6 col-md">
                <q-card flat bordered :class="{ 'bg-green-1': ms.done }">
                  <q-card-section class="q-pa-sm text-center">
                    <div class="text-caption text-grey-7">{{ MILESTONE_LABEL[ms.kind] }}</div>
                    <div class="text-h6">{{ ms.done ? '✓' : ms.remaining }}</div>
                    <div class="text-caption text-grey-7">{{ ms.done ? 'done' : plural(ms.remaining, 'topic') + ' left' }}</div>
                    <div v-if="ms.dueDate" class="text-caption">due {{ ms.dueDate }}</div>
                  </q-card-section>
                </q-card>
              </div>
            </div>
          </q-card-section>
          <q-separator />

          <!-- Task table: the content creator's detail view. Production runs one unit at a
               time — every topic's script in a unit must be ready before that unit's single
               recording session, where every topic in it is recorded together — so each row
               is a whole unit's batch of outstanding scripts, its one recording session, or
               the editor's day before its date, not a per-topic task. -->
          <q-card-section v-if="plan.plan.tasks.length">
            <table class="plan-tasks">
              <thead><tr><th>Unit</th><th>Task</th><th>Topics</th><th>Est.</th><th>Deadline</th></tr></thead>
              <tbody>
                <tr v-for="t in plan.plan.tasks" :key="`${t.unit}-${t.kind}`">
                  <td>{{ t.unit }}<span v-if="m.unit_titles?.[t.unit]"> — {{ m.unit_titles[t.unit] }}</span></td>
                  <td>{{ TASK_LABEL[t.kind] }}</td>
                  <td>
                    <template v-for="(code, i) in t.topics" :key="code">
                      <span v-if="i > 0">, </span><a :href="`#/topic/${code}`">{{ code.split('-').pop() }}</a>
                    </template>
                  </td>
                  <td>{{ t.kind === 'editing' ? '1 day' : fmtMinutes(t.estimatedMinutes) + (t.kind === 'recording' ? ' total' : '') }}</td>
                  <td>{{ t.deadline || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </q-card-section>
          <q-card-section v-else class="text-grey-7">Nothing outstanding — every topic's subtitles are ready for translation.</q-card-section>
          <q-separator />

          <q-card-section class="row items-center gap-sm">
            <q-btn outline dense no-caps icon="content_copy" label="Copy calendar link" @click="copyIcsLink(plan.icsUrl)" />
            <q-btn outline dense no-caps icon="event" label="Copy webcal:// link" @click="copyIcsLink(webcalUrl)">
              <q-tooltip max-width="320px">Outlook and most calendar apps treat a webcal:// link as a direct "subscribe" action.</q-tooltip>
            </q-btn>
            <q-space />
            <q-btn outline dense no-caps icon="mail" label="Send reminder now" :loading="reminding" :disable="!plan.ownerEmail" @click="sendReminder">
              <q-tooltip v-if="!plan.ownerEmail">Set an owner email first.</q-tooltip>
            </q-btn>
          </q-card-section>
        </q-card>
      </q-expansion-item>

      <q-card v-if="plan" flat bordered class="q-mb-md">
        <q-card-section class="row items-center q-pb-sm">
          <q-icon name="sticky_note_2" size="24px" class="q-mr-md text-grey-7" />
          <div>
            <div class="text-body1">Production notes</div>
            <div class="text-caption text-grey-7">
              <template v-if="plan.notesUpdated">Last saved by {{ plan.notesBy }} {{ fmtAgo(plan.notesUpdated) }}</template>
              <template v-else>Anything worth remembering about how this module is being made</template>
            </div>
          </div>
          <q-space />
          <template v-if="notesDirty">
            <StateChip kind="warn" label="unsaved" class="q-mr-sm" />
            <q-btn flat dense no-caps label="Discard" class="q-mr-sm" @click="discardNotes" />
            <q-btn color="primary" dense no-caps label="Save" :loading="notes.saving" @click="saveNotes" />
          </template>
        </q-card-section>
        <q-card-section class="q-pt-none">
          <q-banner v-if="notes.conflict" dense rounded class="bg-warning text-black q-mb-sm">
            {{ plan.notesBy || 'Someone' }} saved these notes while you were editing. Theirs are below; your text is still in the box.
            Merge anything you need, then Save to replace theirs.
            <pre class="notes-theirs q-mt-sm q-mb-none">{{ notes.conflict }}</pre>
          </q-banner>
          <q-input v-model="notes.draft" type="textarea" outlined autogrow :maxlength="20000"
            placeholder="e.g. presenter unavailable until 12 Nov; U03 to be re-filmed after script changes"
            aria-label="Production notes" input-style="min-height: 4.5em"
            @keydown.meta.s.prevent="notesDirty && saveNotes()" @keydown.ctrl.s.prevent="notesDirty && saveNotes()" />
        </q-card-section>
      </q-card>

      <q-card flat bordered>
        <q-card-section class="row items-center gap-sm">
          <strong class="text-caption">Show</strong>
          <q-select v-model="state.filter.wait" dense outlined emit-value map-options :options="waitOptions" style="min-width: 190px" aria-label="Waiting on" />
          <q-checkbox v-model="state.filter.stale" dense label="stale" />
          <q-checkbox v-model="state.filter.blocked" dense label="blocked" />
          <q-toggle v-model="detail" dense label="Show pipeline steps">
            <q-tooltip>One column per step (validate, render, cues, …) for each language</q-tooltip>
          </q-toggle>
          <span class="text-caption text-grey-7">{{ visible.length }} of {{ rows.length }} match</span>
          <q-space />
          <q-btn flat dense no-caps label="Select all in module" @click="selectAll(rows, true)">
            <q-tooltip>Every topic in {{ module }}, whatever the filters show</q-tooltip>
          </q-btn>
          <q-btn flat dense no-caps label="Select matching" @click="visible.filter((r) => r.has_dir).forEach((r) => state.selected.add(r.topic))" />
          <q-btn flat dense no-caps label="Clear selection" @click="state.selected.clear()" />
        </q-card-section>
        <q-separator v-if="nSelected" />
        <q-card-section v-if="nSelected" class="row items-center gap-sm bg-grey-2 bulkbar">
          <strong>{{ nSelected }} selected</strong>
          <q-btn-toggle v-model="state.lang" dense no-caps unelevated toggle-color="primary" 
            :options="[{ label: 'English', value: 'en' }, { label: 'Mandarin', value: 'zh' }]" />
          <q-btn v-for="c in BULK" :key="c" outline dense no-caps :label="c"  @click="bulk(c)">
            <q-tooltip max-width="320px">{{ STEP_HELP[c] }} Runs on the selected topics; you confirm first.</q-tooltip>
          </q-btn>
          <q-checkbox v-model="state.force" dense label="force"  />
          <q-space />
          
        </q-card-section>
        <q-card-section class="scroll">
          <table class="await-grid">
            <thead>
              <tr>
                <th></th><th>Topic</th>
                <template v-for="a in AWAITING" :key="a.key">
                  <th class="c">{{ a.label }}<span class="n">{{ rows.length - waitingOn[a.key] }}/{{ rows.length }}</span></th>
                  <template v-if="a.key === 'script'">
                    <th v-for="mk in MARKS" :key="mk.key" class="c">{{ mk.label }}<span class="n">{{ marksDone[mk.key] }}/{{ rows.length }}</span></th>
                  </template>
                </template>
                <th class="c sep">Composed<span class="n">en</span></th>
                <template v-if="detail">
                  <th v-for="k in detailCols('en')" :key="`en-${k}`" :class="['c st', { sep: k === detailCols('en')[0] }]">{{ k }}<span class="n">en</span></th>
                </template>
                <th v-if="!detail" class="c sep">Pipeline<span class="n">issues</span></th>
                <template v-for="l in langs" :key="l">
                  <th class="c sep">{{ LANG_NAME[l] }}<span class="n">{{ rows.length - waitingTrans[l] }}/{{ rows.length }}</span></th>
                  <th class="c sep">Composed<span class="n">{{ l }}</span></th>
                  <template v-if="detail"><th v-for="k in detailCols(l)" :key="`${l}-${k}`" class="c st">{{ k }}<span class="n">{{ l }}</span></th></template>
                </template>
              </tr>
            </thead>
            <!-- One block per group of module-wide documents, then one per unit (its videos, then
                 its own documents). Document rows line up with the topic columns: English in
                 the Script column, the PDFs in the Composed columns, the Mandarin in its own. -->
            <tbody v-for="sec in sections" :key="sec.key" :class="{ 'doc-group': sec.kind === 'docs' }">
              <tr v-if="sec.kind === 'unit'" :class="['unit-row', { focus: focusUnit === sec.unit }]" :data-unit="sec.unit">
                <th :colspan="99">
                  <input v-if="selectable(sec.topics).length" type="checkbox" class="unit-sel" :aria-label="`Select every topic in ${sec.unit}`"
                    :title="`Select every topic in ${sec.unit}`" :checked="allSelected(sec.topics)" :indeterminate="someSelected(sec.topics)"
                    @click.stop @change="selectAll(sec.topics, ($event.target as HTMLInputElement).checked)">
                  {{ sec.unit }}<span class="t">{{ m.unit_titles?.[sec.unit] || '' }}</span>
                  <span v-if="unitPlan(sec.unit)?.deliveryDate" class="plan-tag"
                    :class="unitPlan(sec.unit)!.onTrack === false ? 'text-negative' : 'text-positive'">
                    <q-icon name="schedule" size="18px" />
                    subtitles due {{ unitPlan(sec.unit)!.deliveryDate }}<template v-if="unitPlan(sec.unit)!.onTrack !== null"> · {{ unitPlan(sec.unit)!.onTrack ? 'on track' : `${plural(unitPlan(sec.unit)!.daysBehind, 'day')} behind` }}</template>
                  </span>
                  <span v-else-if="plan" class="plan-tag text-grey-6">no subtitles date</span>
                </th>
              </tr>
              <tr v-else class="unit-row doc-head">
                <th :colspan="99">
                  <q-icon :name="sec.icon" size="18px" class="q-mr-xs" />
                  <span v-if="sec.group === 'assessment'" class="cursor-pointer doc-head-link" @click="assessmentsOpen = true">{{ sec.label }}</span>
                  <template v-else>{{ sec.label }}</template>
                  <span v-if="sec.translatable" class="t">{{ sec.translated }} of {{ sec.translatable }} translated</span>
                  <span v-if="sec.stale" class="t text-warning">{{ sec.stale }} out of date</span>
                  <span class="doc-actions">
                    <template v-if="sec.group === 'assessment'">
                      <q-btn outline dense no-caps size="sm" icon="assignment" label="Manage…" @click="assessmentsOpen = true">
                        <q-tooltip>Add, edit and delete the assessment briefs, make their PDFs and download them</q-tooltip>
                      </q-btn>
                      <q-btn v-if="briefsNeedPdfs" outline dense no-caps size="sm" icon="picture_as_pdf" label="Make PDFs" :loading="makingPdfs" @click="makeBriefPdfs">
                        <q-tooltip>Makes any assessment PDF that is missing or out of date</q-tooltip>
                      </q-btn>
                      <q-btn v-if="quizzes.length" outline dense no-caps size="sm" icon="quiz" label="Export quizzes to LMS" @click="exportQuizzes">
                        <q-tooltip max-width="320px">{{ STEP_HELP.qti }}</q-tooltip>
                      </q-btn>
                    </template>
                    <q-btn v-if="sec.group === 'extra' && moduleMap?.exists" outline dense no-caps size="sm" icon="auto_awesome_motion"
                      :label="overviewExists ? 'Redraft module overview' : 'Draft module overview'" @click="draftOverview">
                      <q-tooltip max-width="320px">A student-facing overview from the module map, as extra-module-overview.md. Additional documents go out with every translation export and come back as extra-&lt;name&gt;.zh.md.</q-tooltip>
                    </q-btn>
                  </span>
                </th>
              </tr>
              <tr v-if="sec.kind === 'docs' && !sec.items.length" class="doc-row">
                <td></td>
                <td :colspan="99" class="text-caption text-grey-7">
                  {{ sec.group === 'assessment' ? 'No assessment briefs yet: add one from Manage….' : 'None yet.' }}
                </td>
              </tr>
              <tr v-for="r in sec.topics" :key="r.topic" :class="['topic-row', { cloud: isCloud(r), selected: state.selected.has(r.topic), dim: !matches(r) }]">
                <td class="sel">
                  <input v-if="r.has_dir" type="checkbox" :aria-label="`Select ${r.topic}`" :checked="state.selected.has(r.topic)"
                    @change="toggle(r.topic, ($event.target as HTMLInputElement).checked)">
                </td>
                <td>
                  <a :href="`#/topic/${r.topic}`" class="tname" @click="cellClick($event, r)">
                    <strong>{{ r.code }}</strong>{{ isCloud(r) ? ' ☁' : '' }}<span v-if="r.title" class="t">{{ r.title }}</span>
                    <span v-if="r.unreviewed_mistranscriptions" class="unrev">✎{{ r.unreviewed_mistranscriptions }}<q-tooltip>suspected mis-transcriptions to review</q-tooltip></span>
                  </a>
                </td>
                <template v-for="a in AWAITING" :key="a.key">
                <td class="c">
                  <q-icon v-if="have(r, a.key)" :name="a.key === 'script' && scriptIssue(r.en) ? (scriptIssue(r.en) === 'error' ? 'error' : 'warning') : 'check_circle'"
                    :color="a.key === 'script' && scriptIssue(r.en) ? (scriptIssue(r.en) === 'error' ? 'negative' : 'warning') : 'positive'" size="20px">
                    <q-tooltip style="white-space: pre-line">{{ a.help }} received{{ a.key === 'script' && scriptIssue(r.en) ? '\n' + scriptTip(r.en) : '' }}</q-tooltip>
                  </q-icon>
                  <q-icon v-else name="hourglass_empty" color="grey-6" size="20px"><q-tooltip>Waiting for {{ a.help }}</q-tooltip></q-icon>
                </td>
                <template v-if="a.key === 'script'">
                <td v-for="mk in MARKS" :key="mk.key" class="c">
                  <q-checkbox v-if="r.has_dir" dense size="sm" :model-value="markDone(r, mk.key)" :disable="!!markImplied(r, mk.key)"
                    :aria-label="`${mk.label}: ${r.topic}`" @update:model-value="(v: boolean) => toggleMark(r, mk.key, v)">
                    <q-tooltip>{{ markTip(r, mk) }}</q-tooltip>
                  </q-checkbox>
                </td>
                </template>
                </template>
                <td class="c sep">
                  <q-btn v-if="composeOutput(r, 'en')" round flat dense size="sm" icon="play_circle"
                    :color="composeOutput(r, 'en')!.draft ? 'warning' : 'positive'" @click="openComposeVideo(r, 'en')">
                    <q-tooltip style="white-space: pre-line">{{ composeOutput(r, 'en')!.draft ? 'Draft preview' : 'Final composed video' }}{{ composeOutput(r, 'en')!.stale ? ' (out of date)' : '' }} · {{ fmtAgo(composeOutput(r, 'en')!.mtime) }}</q-tooltip>
                  </q-btn>
                  <q-icon v-else name="remove" color="grey-5" size="20px"><q-tooltip>No composed video yet</q-tooltip></q-icon>
                </td>
                <template v-if="detail">
                  <td v-for="k in detailCols('en')" :key="`en-${k}`" :class="['c st', { sep: k === detailCols('en')[0] }]">
                    <q-icon v-if="k === 'bumpers'" :name="STEP_ICON[bumperStatus(r, 'en')][0]" :color="STEP_ICON[bumperStatus(r, 'en')][1]" size="18px">
                      <q-tooltip style="white-space: pre-line">{{ bumperTip('EN bumpers', r, 'en') }}</q-tooltip>
                    </q-icon>
                    <q-icon v-else :name="STEP_ICON[stepStatus(r.en.steps[k], k, r.en)][0]" :color="STEP_ICON[stepStatus(r.en.steps[k], k, r.en)][1]" size="18px">
                      <q-tooltip style="white-space: pre-line">{{ stepTip(`EN ${k}`, r.en.steps[k], k, r.en) }}</q-tooltip>
                    </q-icon>
                  </td>
                </template>
                <td v-if="!detail" class="c sep">
                  <q-icon v-if="pipelineSeverity(r)" :name="pipelineSeverity(r) === 'failed' ? 'error' : 'update'" :color="pipelineSeverity(r) === 'failed' ? 'negative' : 'warning'" size="20px">
                    <q-tooltip style="white-space: pre-line">{{ pipelineTip(r) }}</q-tooltip>
                  </q-icon>
                </td>
                <template v-for="l in langs" :key="l">
                <td class="c sep">
                  <q-icon v-if="issue(r[l])" :name="issue(r[l]) === 'error' ? 'error' : 'warning'" :color="issue(r[l]) === 'error' ? 'negative' : 'warning'" size="20px">
                    <q-tooltip style="white-space: pre-line">{{ halfTip(r[l], l) }}{{ '\n' + issueTip(r[l]) }}</q-tooltip>
                  </q-icon>
                  <q-icon v-else-if="translated(r, l)" name="check_circle" color="positive" size="20px"><q-tooltip>{{ LANG_NAME[l] }} copy in the system</q-tooltip></q-icon>
                  <q-icon v-else-if="textReturned(r, l)" name="image_not_supported" color="warning" size="20px">
                    <q-tooltip>{{ LANG_NAME[l] }} text in; {{ imagesMissing(r) }} of {{ imagesNeeded(r).length }} slide images still to translate</q-tooltip>
                  </q-icon>
                  <q-icon v-else name="hourglass_empty" color="grey-6" size="20px"><q-tooltip style="white-space: pre-line">{{ halfTip(r[l], l) }}</q-tooltip></q-icon>
                </td>
                <td class="c sep">
                  <q-btn v-if="composeOutput(r, l)" round flat dense size="sm" icon="play_circle"
                    :color="composeOutput(r, l)!.draft ? 'warning' : 'positive'" @click="openComposeVideo(r, l)">
                    <q-tooltip style="white-space: pre-line">{{ composeOutput(r, l)!.draft ? 'Draft preview' : 'Final composed video' }}{{ composeOutput(r, l)!.stale ? ' (out of date)' : '' }} · {{ fmtAgo(composeOutput(r, l)!.mtime) }}</q-tooltip>
                  </q-btn>
                  <q-icon v-else name="remove" color="grey-5" size="20px"><q-tooltip>No composed video yet</q-tooltip></q-icon>
                </td>
                <template v-if="detail">
                  <td v-for="k in detailCols(l)" :key="`${l}-${k}`" class="c st">
                    <q-icon v-if="k === 'bumpers'" :name="STEP_ICON[bumperStatus(r, l)][0]" :color="STEP_ICON[bumperStatus(r, l)][1]" size="18px">
                      <q-tooltip style="white-space: pre-line">{{ bumperTip(`${l.toUpperCase()} bumpers`, r, l) }}</q-tooltip>
                    </q-icon>
                    <q-icon v-else :name="STEP_ICON[stepStatus(r[l].steps[k], k, r[l])][0]" :color="STEP_ICON[stepStatus(r[l].steps[k], k, r[l])][1]" size="18px">
                      <q-tooltip style="white-space: pre-line">{{ stepTip(`${l.toUpperCase()} ${k}`, r[l].steps[k], k, r[l]) }}</q-tooltip>
                    </q-icon>
                  </td>
                </template>
                </template>
              </tr>
              <tr v-for="d in sec.items" :key="d.path" :class="['topic-row doc-row', { dim: !docMatches(d) }]">
                <td class="sel"></td>
                <td>
                  <!-- Module map: edit, with view, download and its PDF in the menu. -->
                  <template v-if="d.group === 'map' && !isReadingList(d)">
                    <q-btn-dropdown v-if="docExists(d)" split flat dense no-caps :label="docLabel(d)" :to="`/edit-doc/${d.path}`" class="doc-menu">
                      <q-list>
                        <q-item clickable v-close-popup :to="`/doc/${d.path}`">
                          <q-item-section avatar><q-icon name="visibility" /></q-item-section>
                          <q-item-section>View</q-item-section>
                        </q-item>
                        <q-item clickable v-close-popup :href="fileUrl(d.path, null, `download=${module}-course-map.md`)">
                          <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                          <q-item-section>Download</q-item-section>
                        </q-item>
                        <q-item v-if="d.en?.pdf?.exists" clickable v-close-popup :href="fileUrl(d.en.pdf.path, null, `download=${module}-map.pdf`)">
                          <q-item-section avatar><q-icon name="download" :color="d.en.pdf.stale ? 'warning' : 'primary'" /></q-item-section>
                          <q-item-section>{{ d.en.pdf.stale ? 'Download PDF (out of date)' : 'Download PDF' }}</q-item-section>
                        </q-item>
                        <q-item v-if="d.en?.pdf && (!d.en.pdf.exists || d.en.pdf.stale)" clickable v-close-popup @click="exportModuleMapPdf">
                          <q-item-section avatar><q-icon name="picture_as_pdf" /></q-item-section>
                          <q-item-section>{{ d.en.pdf.exists ? 'Update PDF' : 'Export PDF' }}</q-item-section>
                        </q-item>
                      </q-list>
                    </q-btn-dropdown>
                    <span v-else class="text-grey-7">Module map — missing<q-tooltip>Not in the working copy yet</q-tooltip></span>
                  </template>
                  <!-- Reading list, in two steps: extract the units' Reading paragraphs for checking,
                       then upload the checked copy as the published list (see exportReadingList). -->
                  <q-btn-dropdown v-else-if="d.group === 'map'" v-model="readingListMenu" flat dense no-caps class="doc-menu" :loading="publishingReadingList"
                    :label="docExists(d) ? 'Reading list' : 'Reading list (not published)'">
                    <q-list style="min-width: 260px">
                      <q-item-label header>1 · Extract for verification</q-item-label>
                      <q-item v-if="m.reading_list?.exists" clickable v-close-popup :href="fileUrl(m.reading_list.path, null, `download=${module}-reading-list-extract.md`)">
                        <q-item-section avatar><q-icon name="download" :color="m.reading_list.stale ? 'warning' : 'primary'" /></q-item-section>
                        <q-item-section>{{ m.reading_list.stale ? 'Download extract (out of date)' : 'Download extract' }}</q-item-section>
                      </q-item>
                      <q-item v-if="m.reading_list && (!m.reading_list.exists || m.reading_list.stale)" clickable v-close-popup @click="exportReadingList">
                        <q-item-section avatar><q-icon name="menu_book" /></q-item-section>
                        <q-item-section>
                          <q-item-label>{{ m.reading_list.exists ? 'Extract again' : 'Extract reading list' }}</q-item-label>
                          <q-item-label caption>Every unit's Reading paragraph from the module map</q-item-label>
                        </q-item-section>
                      </q-item>
                      <q-item v-if="!m.reading_list" disable>
                        <q-item-section>Needs a module map to extract from</q-item-section>
                      </q-item>
                      <q-separator />
                      <q-item-label header>2 · Published reading list</q-item-label>
                      <!-- The real file input sits invisibly over this item (as q-file does), so the click
                           lands on it and the browser opens its picker natively; a script-triggered
                           input.click() isn't honoured everywhere. No v-close-popup: the menu has to stay
                           mounted until the picker returns, so it's closed from onReadingListPicked. -->
                      <q-item clickable class="relative-position">
                        <q-item-section avatar><q-icon name="upload_file" /></q-item-section>
                        <q-item-section>
                          <q-item-label>{{ docExists(d) ? 'Replace published list…' : 'Upload published list…' }}</q-item-label>
                          <q-item-label caption>The checked markdown; saved as reading-list.md</q-item-label>
                        </q-item-section>
                        <input type="file" class="file-overlay" accept=".md,.markdown,.txt,text/markdown,text/plain"
                          :aria-label="docExists(d) ? 'Replace published reading list' : 'Upload published reading list'"
                          @change="onReadingListPicked" @cancel="readingListMenu = false">
                      </q-item>
                      <template v-if="docExists(d)">
                        <q-item clickable v-close-popup :to="`/doc/${d.path}`">
                          <q-item-section avatar><q-icon name="visibility" /></q-item-section>
                          <q-item-section>View</q-item-section>
                        </q-item>
                        <q-item clickable v-close-popup :to="`/edit-doc/${d.path}`">
                          <q-item-section avatar><q-icon name="edit" /></q-item-section>
                          <q-item-section>Edit</q-item-section>
                        </q-item>
                        <q-item clickable v-close-popup :href="fileUrl(d.path, null, `download=${module}-reading-list.md`)">
                          <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                          <q-item-section>Download</q-item-section>
                        </q-item>
                        <q-item v-if="d.en?.pdf && (!d.en.pdf.exists || d.en.pdf.stale)" clickable v-close-popup @click="exportReadingListPdf">
                          <q-item-section avatar><q-icon name="picture_as_pdf" /></q-item-section>
                          <q-item-section>{{ d.en.pdf.exists ? 'Update PDF' : 'Export PDF' }}</q-item-section>
                        </q-item>
                      </template>
                    </q-list>
                  </q-btn-dropdown>
                  <!-- Assessment briefs and unit activities: edit, with view, the Mandarin and
                       downloads in the menu (and, for a quiz, its QTI package). -->
                  <q-btn-dropdown v-else-if="d.group === 'assessment' || d.group === 'activity'" split flat dense no-caps class="doc-menu"
                    :label="docLabel(d)" :to="`/edit-doc/${d.path}`">
                    <q-list>
                      <q-item clickable v-close-popup :to="`/doc/${d.path}`">
                        <q-item-section avatar><q-icon name="visibility" /></q-item-section>
                        <q-item-section>View</q-item-section>
                      </q-item>
                      <q-item v-if="d.zh" clickable v-close-popup :to="`/edit-doc/${d.zh.path}`">
                        <q-item-section avatar><q-icon name="translate" /></q-item-section>
                        <q-item-section>Edit Mandarin</q-item-section>
                      </q-item>
                      <q-item clickable v-close-popup :href="fileUrl(d.path, null, `download=${module}-${fileName(d.path)}`)">
                        <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                        <q-item-section>Download English</q-item-section>
                      </q-item>
                      <q-item v-if="d.zh" clickable v-close-popup :href="fileUrl(d.zh.path, null, `download=${module}-${fileName(d.zh.path)}`)">
                        <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                        <q-item-section>Download Mandarin</q-item-section>
                      </q-item>
                      <template v-if="d.en?.quiz">
                        <q-separator />
                        <q-item v-if="d.en.quiz.exists" clickable v-close-popup :href="fileUrl(d.en.quiz.package, null, 'download=1')">
                          <q-item-section avatar><q-icon name="download" :color="d.en.quiz.stale ? 'warning' : 'primary'" /></q-item-section>
                          <q-item-section>{{ d.en.quiz.stale ? 'Download QTI (out of date)' : `Download QTI · ${plural(d.en.quiz.questions, 'question')}` }}</q-item-section>
                        </q-item>
                        <q-item v-if="!d.en.quiz.exists || d.en.quiz.stale" clickable v-close-popup
                          @click="beacon.runJob('qti', [`${module}/${d.unit}`], { force: true })">
                          <q-item-section avatar><q-icon name="quiz" /></q-item-section>
                          <q-item-section>{{ d.en.quiz.exists ? 'Update QTI' : 'Export QTI' }}</q-item-section>
                        </q-item>
                      </template>
                    </q-list>
                  </q-btn-dropdown>
                  <!-- Additional documents: view, and download either language. -->
                  <q-btn-dropdown v-else flat dense no-caps class="doc-menu" :label="docLabel(d)">
                    <q-list>
                      <q-item clickable v-close-popup :to="`/doc/${d.path}`">
                        <q-item-section avatar><q-icon name="visibility" /></q-item-section>
                        <q-item-section>View</q-item-section>
                      </q-item>
                      <q-item clickable v-close-popup :href="fileUrl(d.path, null, `download=${module}-${fileName(d.path)}`)">
                        <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                        <q-item-section>Download English</q-item-section>
                      </q-item>
                      <q-item v-if="d.translated" clickable v-close-popup :href="fileUrl(zhPath(d.path), null, `download=${module}-${fileName(zhPath(d.path))}`)">
                        <q-item-section avatar><q-icon name="download" color="primary" /></q-item-section>
                        <q-item-section>Download Mandarin</q-item-section>
                      </q-item>
                    </q-list>
                  </q-btn-dropdown>
                  <span v-if="d.en?.quiz" :class="['doc-tag', d.en.quiz.stale ? 'text-warning' : 'text-grey-7']">
                    QTI · {{ !d.en.quiz.exists ? 'not exported' : d.en.quiz.stale ? 'out of date' : plural(d.en.quiz.questions, 'question') }}
                  </span>
                  <span v-if="docName(d) !== docLabel(d)" class="doc-path text-mono">{{ docName(d) }}</span>
                </td>
                <template v-for="a in AWAITING" :key="a.key">
                  <td class="c">
                    <q-icon v-if="a.key === 'script'" :name="docEnglish(d).icon" :color="docEnglish(d).color" size="20px">
                      <q-tooltip>{{ docEnglish(d).tip }}</q-tooltip>
                    </q-icon>
                    <span v-else class="na">—</span>
                  </td>
                  <template v-if="a.key === 'script'">
                    <td v-for="mk in MARKS" :key="mk.key" class="c"><span class="na">—</span></td>
                  </template>
                </template>
                <td class="c sep">
                  <q-btn v-if="pdfCell(d.en?.pdf, 'en')?.href" round flat dense size="sm" :icon="pdfCell(d.en?.pdf, 'en')!.icon"
                    :color="pdfCell(d.en?.pdf, 'en')!.color" :href="pdfCell(d.en?.pdf, 'en')!.href!">
                    <q-tooltip>{{ pdfCell(d.en?.pdf, 'en')!.tip }}</q-tooltip>
                  </q-btn>
                  <q-icon v-else-if="pdfCell(d.en?.pdf, 'en')" name="remove" color="grey-5" size="20px"><q-tooltip>{{ pdfCell(d.en?.pdf, 'en')!.tip }}</q-tooltip></q-icon>
                  <span v-else class="na">—</span>
                </td>
                <td v-if="detail" :colspan="detailCols('en').length" class="sep"></td>
                <td v-else class="c sep"></td>
                <template v-for="l in langs" :key="l">
                  <td class="c sep">
                    <q-icon v-if="docMandarin(d)" :name="docMandarin(d)!.icon" :color="docMandarin(d)!.color" size="20px">
                      <q-tooltip>{{ docMandarin(d)!.tip }}</q-tooltip>
                    </q-icon>
                    <span v-else class="na">—<q-tooltip>Not translated</q-tooltip></span>
                  </td>
                  <td class="c sep">
                    <q-btn v-if="pdfCell(d.zh?.pdf, l)?.href" round flat dense size="sm" :icon="pdfCell(d.zh?.pdf, l)!.icon"
                      :color="pdfCell(d.zh?.pdf, l)!.color" :href="pdfCell(d.zh?.pdf, l)!.href!">
                      <q-tooltip>{{ pdfCell(d.zh?.pdf, l)!.tip }}</q-tooltip>
                    </q-btn>
                    <q-icon v-else-if="pdfCell(d.zh?.pdf, l)" name="remove" color="grey-5" size="20px"><q-tooltip>{{ pdfCell(d.zh?.pdf, l)!.tip }}</q-tooltip></q-icon>
                    <span v-else class="na">—</span>
                  </td>
                  <td v-if="detail" :colspan="detailCols(l).length"></td>
                </template>
              </tr>
            </tbody>
          </table>
        </q-card-section>
      </q-card>
      <p class="text-caption text-grey-7 q-mt-md">
        <q-icon name="check_circle" color="positive" /> received / in the system ·
        <q-icon name="hourglass_empty" color="grey-6" /> waiting ·
        <q-icon name="image_not_supported" color="warning" /> Mandarin text in, slide images still to translate ·
        <q-icon name="check_box" color="primary" /> filmed / edited, ticked by hand before the recording is uploaded ·
        <q-icon name="warning" color="warning" /> validation warnings ·
        <q-icon name="error" color="negative" /> errors, blocked or a failed step ·
        <q-icon name="update" color="warning" /> a step is out of date ·
        <q-icon name="play_circle" color="positive" /> composed, final <q-icon name="play_circle" color="warning" /> composed, draft only ·
        <q-icon name="picture_as_pdf" color="positive" /> a document's PDF (in the Composed columns), click to download.
        A ☁ topic has cloud-only files. Click a row to open it; ⌘-click or tick to select.
      </p>

      <q-dialog v-model="videoDialog.open">
        <q-card style="width: 960px; max-width: 95vw;">
          <q-card-section class="row items-center q-pb-sm">
            <div class="text-subtitle1 text-weight-medium">{{ videoDialog.title }}</div>
            <StateChip v-if="videoDialog.draft" kind="warn" label="draft only" class="q-ml-sm" />
            <q-space />
            <q-btn icon="close" flat round dense v-close-popup />
          </q-card-section>
          <q-card-section class="q-pa-none">
            <video v-if="videoDialog.open" :src="videoDialog.src" controls autoplay
              style="width: 100%; max-height: 75vh; display: block; background: black;" />
          </q-card-section>
        </q-card>
      </q-dialog>
    </template>
  </q-page>
</template>

<style scoped>
.doc-head .doc-actions { float: right; display: inline-flex; gap: 6px; font-weight: 400; }
.doc-head-link:hover { color: var(--q-primary); text-decoration: underline; }
.doc-row .doc-menu { font-weight: 600; }
.doc-row .doc-tag { margin-left: 8px; font-size: 11px; white-space: nowrap; }
.doc-row .doc-path { margin-left: 10px; font-size: 11px; opacity: .6; }
.doc-row .na { color: var(--q-grey-5, #bdbdbd); }
.unit-sel { margin: 0 8px 0 0; vertical-align: middle; cursor: pointer; }
body.body--dark .bulkbar { background: rgba(255, 255, 255, .04) !important; }
body.body--dark .planning-card :deep(.bg-green-1) { background: rgba(76, 175, 80, .12) !important; }
/* The reading list's file input, invisible over its menu item, taking the click itself. */
.file-overlay { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; font-size: 0; }
.notes-theirs { white-space: pre-wrap; font-family: inherit; max-height: 12em; overflow: auto; opacity: .85; }
.plan-tasks { width: 100%; border-collapse: collapse; }
.plan-tasks th { text-align: left; font-weight: normal; color: var(--q-grey-7, #757575); font-size: 12px; padding: 4px 8px; }
.plan-tasks td { padding: 4px 8px; border-top: 1px solid rgba(0, 0, 0, .06); }
/* The browser's own calendar-picker glyph on a native <input type="date"> lives inside the
   UA's own shadow DOM, not ours to lay out — it can't be made to line up with a Quasar
   append icon reliably across browsers. Hidden entirely in favour of the prepend q-icon
   above, which opens the same native picker (via showPicker()) but is laid out by Quasar
   like every other icon in the app. */
.unit-date-input :deep(input[type='date']::-webkit-calendar-picker-indicator) { display: none; }
</style>
