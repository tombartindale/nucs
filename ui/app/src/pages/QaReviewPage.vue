<script setup lang="ts">
// One Mandarin QA item: the composed video (with its English and Mandarin subtitles side by
// side) or a document (an activity, assignment brief or additional document) beside its English,
// with its verdict and comment thread. A comment can point at a moment in the video or a line
// of the document; clicking that anchor jumps there.
//
// Selecting Mandarin wording offers "Suggest": the selection becomes the suggestion's original,
// so the reviewer only types the new wording. A suggestion can be remembered as an agreed
// change; wherever that wording turns up again (here or in any other item) the row is marked,
// offering the agreed wording when the context matches and showing it for checking otherwise.
// Nothing here edits the files: agreed changes only ever become suggestions.
import { computed, nextTick, ref, shallowRef, watch } from 'vue';
import { useRouter } from 'vue-router';
import type { QaComment, QaCommentKind, QaItemResponse, QaMemory, QaMemoryResponse, QaStatus } from '@beacon/shared';
import { api, fileUrl } from '@/api';
import PageHeader from '@/components/PageHeader.vue';
import StateChip from '@/components/StateChip.vue';
import { confirm } from '@/composables/confirm';
import { useQaFilter } from '@/composables/qaFilter';
import { fmtAgo, fmtTime, QA_STATUS, QA_TYPE, topicPath } from '@/format';
import { alignActivity, memoryMatches, pairCues, parseCues, type CuePair, type MemoryMatch } from '@/qaText';
import { useBeacon } from '@/stores/beacon';

const props = defineProps<{ item: string; startAt: number | null; line: number | null }>();
const beacon = useBeacon();
const router = useRouter();
const { items: filtered } = useQaFilter();

const data = shallowRef<QaItemResponse | null>(null);
const error = ref<string | null>(null);
const busy = ref(false);
const qa = computed(() => data.value?.item ?? null);
const isVideo = computed(() => qa.value?.type === 'video');

async function load() {
  try {
    data.value = await api<QaItemResponse>(`/api/qa/item/${encodeURIComponent(props.item)}`);
    error.value = null;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
// Someone else commenting, changing the verdict or remembering a change shows up here without a reload.
watch(() => [props.item, beacon.qaTick], () => { void load(); }, { immediate: true });

async function send<T extends QaItemResponse>(path: string, method: string, body?: unknown): Promise<T | null> {
  busy.value = true;
  try {
    const r = await api<T>(path, { method, body });
    data.value = r;
    return r;
  } catch (e) {
    beacon.toast((e as Error).message, true);
    return null;
  } finally {
    busy.value = false;
  }
}
const itemPath = computed(() => `/api/qa/item/${encodeURIComponent(props.item)}`);

// -- the viewer ---------------------------------------------------------------------------------
const video = ref<HTMLVideoElement | null>(null);
const time = ref(0);
let seeked = false;
function onMeta() {
  if (!seeked && props.startAt !== null && video.value) { video.value.currentTime = props.startAt; seeked = true; }
  // Mandarin subtitles on by default: they are half of what is being reviewed. The English
  // is in the table below, and can be switched on in the player instead.
  const tracks = video.value?.textTracks;
  if (tracks) for (let i = 0; i < tracks.length; i++) tracks[i].mode = tracks[i].language === 'zh' ? 'showing' : 'disabled';
}
function seek(t: number) {
  if (!video.value) return;
  video.value.currentTime = t;
  void video.value.play().catch(() => {});
}

// The subtitles, English beside Mandarin, read from the files rather than the player so they
// are there (and selectable) whatever the player is doing.
const pairs = ref<CuePair[]>([]);
const subsError = ref<string | null>(null);
async function fetchText(path: string, mtime: string | null) {
  const res = await fetch(fileUrl(path, mtime, 'view=1'));
  if (!res.ok) throw new Error(`${path}: ${res.status} ${res.statusText}`);
  return res.text();
}
/** A subtitle file as WebVTT on the composed video's timeline: the server adds the intro's
 *  length, so the table, the player and comment anchors all use the time that plays. */
function subsUrl(path: string) {
  const q = qa.value!;
  return fileUrl(path, q.mtime, `format=vtt${q.srtOffset ? `&offset=${q.srtOffset}` : ''}`);
}
async function fetchSubs(path: string) {
  const res = await fetch(subsUrl(path));
  if (!res.ok) throw new Error(`${path}: ${res.status} ${res.statusText}`);
  return res.text();
}
async function loadSubs() {
  pairs.value = [];
  subsError.value = null;
  const q = qa.value;
  if (!q || q.type !== 'video' || !q.srt) return;
  try {
    const [zh, en] = await Promise.all([fetchSubs(q.srt), q.srtEn ? fetchSubs(q.srtEn) : Promise.resolve('')]);
    pairs.value = pairCues(parseCues(zh), parseCues(en));
  } catch (e) {
    subsError.value = `Could not load the subtitles: ${(e as Error).message}`;
  }
}
watch(() => (qa.value ? `${qa.value.srt}|${qa.value.srtEn}+${qa.value.srtOffset}@${qa.value.mtime}` : ''), () => { void loadSubs(); });
const activeCue = computed(() => pairs.value.findIndex((p) => time.value >= p.start && time.value < p.end));
const follow = ref(true);
const cueBox = ref<HTMLElement | null>(null);
watch(activeCue, (i) => {
  if (!follow.value || i < 0 || pick.value || !cueBox.value) return;
  const row = cueBox.value.querySelector<HTMLElement>(`#C${i}`);
  if (row) cueBox.value.scrollTop = row.offsetTop - cueBox.value.clientHeight / 3;
});
const cueAt = (t: number | null) => (t === null ? -1 : pairs.value.findIndex((p) => t >= p.start - 0.05 && t < p.end));

const text = ref<string | null>(null);
const lines = computed(() => (text.value ?? '').replace(/\r\n/g, '\n').split('\n'));
const selectedLine = ref<number | null>(null);
// The English activity beside it: lined up by section and paragraph (see alignActivity), since
// a translation's lines do not correspond to the original's.
const textEn = ref<string | null>(null);
const enCells = computed(() => (textEn.value === null ? null : alignActivity(lines.value, textEn.value)));
/** The English a Mandarin line (0-based) sits beside: the cell covering it. */
function enForLine(i: number): string | null {
  const cells = enCells.value;
  if (!cells) return null;
  for (let k = i; k >= 0; k--) if (cells[k]) return cells[k]!.text || null;
  return null;
}
async function loadText() {
  text.value = null;
  textEn.value = null;
  if (!qa.value || qa.value.type === 'video') return;
  const q = qa.value;
  try {
    // The English has its own mtime; asking afresh each load keeps it current.
    const [zh, en] = await Promise.all([fetchText(q.path, q.mtime), q.pathEn ? fetchText(q.pathEn, String(Date.now())) : Promise.resolve(null)]);
    text.value = zh;
    textEn.value = en;
  } catch (e) {
    error.value = `Could not load ${qa.value.path}: ${(e as Error).message}`;
    return;
  }
  if (props.line) { await nextTick(); scrollTo(props.line); }
}
watch(() => (qa.value ? `${qa.value.path}@${qa.value.mtime}` : ''), () => { void loadText(); });
function scrollTo(n: number) {
  selectedLine.value = n;
  document.getElementById(`L${n}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
}
function clickLine(n: number) {
  if (!window.getSelection()?.isCollapsed) return;  // finishing a text selection, not picking the line
  selectedLine.value = selectedLine.value === n ? null : n;
}
const commentedLines = computed(() => {
  const m = new Map<number, number>();
  for (const c of data.value?.comments || []) if (c.anchorLine && !c.resolved) m.set(c.anchorLine, (m.get(c.anchorLine) || 0) + 1);
  return m;
});
const commentedCues = computed(() => {
  const s = new Set<number>();
  for (const c of data.value?.comments || []) if (c.anchorT !== null && !c.resolved) s.add(cueAt(c.anchorT));
  return s;
});
const videoMarks = computed(() => (data.value?.comments || []).filter((c) => c.anchorT !== null && !c.resolved));
const duration = ref(0);

function jump(c: QaComment) {
  if (c.anchorT !== null) seek(c.anchorT);
  else if (c.anchorLine !== null) scrollTo(c.anchorLine);
}

// -- select wording, then Suggest ---------------------------------------------------------------
interface Anchor { t: number | null; line: number | null }
interface Pick extends Anchor { text: string; x: number; y: number }
const pick = ref<Pick | null>(null);
/** After mouseup in a Mandarin cue or an activity line: offer Suggest for the selected wording,
 *  provided it lies wholly inside that one cell (a drag in from the English, the timecode or
 *  another line would make an original that can never be matched). */
function onSelect(ev: MouseEvent, anchor: Anchor) {
  const cell = ev.currentTarget as HTMLElement | null;
  // Let the browser settle the selection first.
  setTimeout(() => {
    const sel = window.getSelection();
    const range = sel && !sel.isCollapsed && sel.rangeCount ? sel.getRangeAt(0) : null;
    const inside = !!range && !!cell && cell.contains(range.startContainer) && cell.contains(range.endContainer);
    const t = inside ? sel!.toString().replace(/\s*\n\s*/g, ' ').trim() : '';
    if (!t || !range) { pick.value = null; return; }
    const r = range.getBoundingClientRect();
    pick.value = { ...anchor, text: t, x: r.left + r.width / 2, y: r.bottom + 6 };
  });
}
const clearPick = () => { pick.value = null; };
const composer = ref<{ focus: () => void } | null>(null);

// -- verdict ------------------------------------------------------------------------------------
async function setStatus(status: QaStatus) {
  if (!qa.value || status === qa.value.status && !qa.value.changedSinceReview) return;
  const open = data.value?.comments.filter((c) => !c.resolved).length || 0;
  if (status === 'approved' && open) {
    const ok = await confirm({ title: 'Approve with open comments?', ok: 'Approve',
      lines: [`${open} comment${open === 1 ? ' is' : 's are'} not resolved yet. Approve anyway?`] });
    if (!ok) return;
  }
  await send(`${itemPath.value}/status`, 'PUT', { status });
}

// -- comments -----------------------------------------------------------------------------------
const draft = ref('');
const kind = ref<QaCommentKind>('comment');
const anchor = ref(true);
/** The wording a suggestion replaces, and where it was found: set by Suggest, not by typing. */
const original = ref<string | null>(null);
const pinned = ref<Anchor | null>(null);
const anchorLabel = computed(() => {
  if (pinned.value) return pinned.value.t !== null ? `at ${fmtTime(pinned.value.t)}` : `on line ${pinned.value.line}`;
  if (isVideo.value) return `at ${fmtTime(time.value)}`;
  return selectedLine.value ? `on line ${selectedLine.value}` : null;
});
function startSuggestion(text: string, at: Anchor, wording = '') {
  kind.value = 'suggestion';
  original.value = text;
  pinned.value = { t: at.t, line: at.line };
  anchor.value = true;
  draft.value = wording;
  if (at.line !== null) selectedLine.value = at.line;
  void nextTick(() => composer.value?.focus());
}
function suggestPick() {
  if (!pick.value) return;
  startSuggestion(pick.value.text, pick.value);
  window.getSelection()?.removeAllRanges();
  pick.value = null;
}
function clearOriginal() { original.value = null; pinned.value = null; }
async function post(body: string, k: QaCommentKind, at: Anchor | null, orig: string | null) {
  return send(`${itemPath.value}/comments`, 'POST', {
    body, kind: k, anchorT: at?.t ?? null, anchorLine: at?.line ?? null, original: k === 'suggestion' ? orig : null,
  });
}
async function addComment() {
  const body = draft.value.trim();
  if (!body) return;
  const at: Anchor | null = !(anchor.value && anchorLabel.value) ? null
    : pinned.value ?? (isVideo.value ? { t: Math.round(time.value * 10) / 10, line: null } : { t: null, line: selectedLine.value });
  if (await post(body, kind.value, at, original.value)) { draft.value = ''; clearOriginal(); }
}
const resolve = (c: QaComment) => send(`/api/qa/comments/${c.id}`, 'PATCH', { resolved: !c.resolved });
async function remove(c: QaComment) {
  if (!await confirm({ title: 'Delete this comment?', ok: 'Delete', danger: true, lines: [c.body.slice(0, 200)] })) return;
  await send(`/api/qa/comments/${c.id}`, 'DELETE');
}
const showResolved = ref(true);
const comments = computed(() => (data.value?.comments || []).filter((c) => showResolved.value || !c.resolved));
const resolvedCount = computed(() => (data.value?.comments || []).filter((c) => c.resolved).length);

// -- agreed changes -----------------------------------------------------------------------------
const memory = computed(() => data.value?.memory ?? []);
const rememberedBy = computed(() => new Map(memory.value.filter((m) => m.commentId !== null).map((m) => [m.commentId!, m])));
async function setMemory(path: string, method: string, body?: unknown) {
  busy.value = true;
  try {
    const r = await api<QaMemoryResponse>(path, { method, body });
    if (data.value) data.value = { ...data.value, memory: r.memory };
  } catch (e) {
    beacon.toast((e as Error).message, true);
  } finally {
    busy.value = false;
  }
}
async function remember(c: QaComment) {
  if (!c.original) return;
  const i = cueAt(c.anchorT);
  const context = c.anchorT !== null ? (i >= 0 ? pairs.value[i].en || null : null)
    : c.anchorLine !== null ? enForLine(c.anchorLine - 1) : null;
  await setMemory('/api/qa/memory', 'POST', {
    original: c.original, replacement: c.body.trim(), context,
    item: c.item, commentId: c.id,
  });
}
async function forget(m: QaMemory) {
  if (!await confirm({ title: 'Forget this agreed change?', ok: 'Forget', danger: true,
    lines: [`${m.original} → ${m.replacement}`, 'It will no longer be offered where this wording appears. Comments already made stay.'] })) return;
  await setMemory(`/api/qa/memory/${m.id}`, 'DELETE');
}

/** Agreed changes that apply to a row, less any already suggested there. */
function matchesFor(zh: string, en: string | null, at: Anchor): MemoryMatch[] {
  if (!memory.value.length || !zh.trim()) return [];
  const here = (data.value?.comments || []).filter((c) => c.original && (at.t !== null ? cueAt(c.anchorT) === cueAt(at.t) : c.anchorLine === at.line));
  return memoryMatches(zh, en, memory.value).filter((m) => !here.some((c) => c.original === m.found));
}
const cueMatches = computed(() => pairs.value.map((p) => matchesFor(p.zh, p.en || null, { t: p.start, line: null })));
const lineMatches = computed(() => (isVideo.value ? [] : lines.value.map((l, i) => matchesFor(l, enForLine(i), { t: null, line: i + 1 }))));
const matchCount = computed(() => (isVideo.value ? cueMatches.value : lineMatches.value).filter((m) => m.length).length);
/** Same wording in the same context: post the agreed wording straight away. Otherwise put it in
 *  the box for the reviewer to check and adjust first. */
async function useMatch(m: MemoryMatch, at: Anchor) {
  if (m.kind === 'exact') await post(m.memory.replacement, 'suggestion', at, m.found);
  else startSuggestion(m.found, at, m.memory.replacement);
}
const fromItem = (m: QaMemory) => (m.item && m.item !== props.item ? m.item.replace(/^\w+:/, '') : null);

// -- navigation ---------------------------------------------------------------------------------
const neighbours = computed(() => {
  const list = filtered.value;
  const i = list.findIndex((x) => x.item === props.item);
  const others = list.filter((x) => x.item !== props.item);
  if (!others.length) return { prev: null, next: null };
  if (i < 0) return { prev: null, next: others[0] };
  return { prev: list[i - 1] ?? null, next: list[i + 1] ?? null };
});
const go = (item: string) => router.push(`/qa/${item}`);
watch(() => props.item, () => { seeked = false; selectedLine.value = null; draft.value = ''; time.value = 0; clearOriginal(); pick.value = null; });

const crumbs = computed(() => [{ label: 'QA', to: '/qa' }, { label: qa.value ? (qa.value.topic ?? `${qa.value.module}-${qa.value.unit}`) : props.item }]);
const sourceLink = computed(() => {
  const q = qa.value;
  if (!q) return null;
  return q.type === 'video' ? `/topic/${q.topic}` : `/doc/${q.path}`;
});
</script>

<template>
  <q-page padding class="page-max" @mousedown="clearPick">
    <PageHeader :title="qa ? `${qa.title}` : 'QA'" :crumbs="crumbs"
      :sub="qa ? `${QA_TYPE[qa.type].long} · ${qa.topic ? topicPath(qa.topic) : qa.path}` : ''">
      <q-btn flat dense no-caps icon="chevron_left" label="Previous" :disable="!neighbours.prev" @click="neighbours.prev && go(neighbours.prev.item)" />
      <q-btn flat dense no-caps icon-right="chevron_right" label="Next" :disable="!neighbours.next" @click="neighbours.next && go(neighbours.next.item)" />
      <q-btn v-if="sourceLink" outline no-caps icon="open_in_new" :label="qa?.type === 'video' ? 'Topic' : 'Document'" :to="sourceLink" />
    </PageHeader>

    <q-banner v-if="error" class="bg-negative text-white q-mb-md" rounded>{{ error }}</q-banner>

    <div v-if="qa" class="row q-col-gutter-md">
      <!-- the viewer -->
      <div class="col-12 col-md-8">
        <q-banner v-if="qa.changedSinceReview" dense rounded class="bg-orange-2 text-black q-mb-sm">
          <template #avatar><q-icon name="update" /></template>
          This file{{ qa.englishChanged ? ', or the English it translates,' : '' }} has changed since {{ qa.statusBy || 'someone' }} marked it {{ QA_STATUS[qa.status].label.toLowerCase() }}. Look again and give a new verdict.
        </q-banner>
        <q-banner v-if="qa.englishChanged" dense rounded class="bg-orange-2 text-black q-mb-sm">
          <template #avatar><q-icon name="translate" /></template>
          The English has changed since this was translated. Check whether the Mandarin still says the same: if not, ask for
          changes, or send the English for translation again. This note stays until a new translation comes in; a verdict
          given now takes the item off the review list until the English changes again.
        </q-banner>
        <q-banner v-if="qa.stale" dense rounded class="bg-orange-2 text-black q-mb-sm">
          <template #avatar><q-icon name="warning" /></template>
          This video is older than its sources: it needs composing again, so what you see may not be final.
        </q-banner>

        <template v-if="qa.type === 'video'">
          <q-card flat bordered>
            <video :key="qa.path" ref="video" class="qa-video" :src="fileUrl(qa.path, qa.mtime)" controls preload="metadata" playsinline
              @loadedmetadata="onMeta(); duration = video?.duration || 0" @timeupdate="time = video?.currentTime || 0">
              <track v-if="qa.srt" kind="subtitles" srclang="zh" label="中文" default :src="subsUrl(qa.srt)">
              <track v-if="qa.srtEn" kind="subtitles" srclang="en" label="English" :src="subsUrl(qa.srtEn)">
            </video>
            <div v-if="duration && videoMarks.length" class="qa-marks">
              <span v-for="c in videoMarks" :key="c.id" class="qa-mark" :class="[`mark-${c.kind}`, { 'mark-earlier': c.earlierVersion }]"
                :style="{ left: `${(100 * c.anchorT!) / duration}%` }" @click="jump(c)">
                <q-tooltip>{{ fmtTime(c.anchorT) }} · {{ c.body.slice(0, 120) }}</q-tooltip>
              </span>
            </div>
            <div class="row items-center q-px-md q-py-sm text-caption text-grey-7 gap-sm">
              <span>{{ fmtTime(time) }}</span>
              <q-space />
              <span v-if="!qa.srt" class="text-warning">No Mandarin subtitle file found for this topic.</span>
              <q-btn flat dense no-caps size="sm" icon="download" label="Download" :href="fileUrl(qa.path, qa.mtime, 'download=1')" />
            </div>
          </q-card>

          <q-card v-if="qa.srt" flat bordered class="q-mt-md">
            <q-card-section class="row items-center q-py-sm gap-sm">
              <div class="text-subtitle2">Subtitles</div>
              <span class="text-caption text-grey-7">Select Mandarin wording to suggest a change.</span>
              <q-space />
              <StateChip v-if="matchCount" kind="info" icon="bookmark" :label="`${matchCount} agreed change${matchCount === 1 ? '' : 's'} apply`" />
              <q-toggle v-model="follow" dense size="sm" label="Follow video" class="text-caption" />
            </q-card-section>
            <q-banner v-if="subsError" dense class="bg-negative text-white">{{ subsError }}</q-banner>
            <q-banner v-else-if="!qa.srtEn" dense class="bg-orange-1 text-black text-caption">No English subtitles found for this topic: showing the Mandarin only.</q-banner>
            <div ref="cueBox" class="qa-cues" @scroll="clearPick">
              <table class="qa-cuetable">
                <thead>
                  <tr><th class="t" /><th v-if="qa.srtEn">English</th><th>中文</th><th class="cm" /></tr>
                </thead>
                <tbody>
                  <tr v-for="(p, i) in pairs" :id="`C${i}`" :key="i" class="qa-cue"
                    :class="{ active: i === activeCue, commented: commentedCues.has(i) }">
                    <td class="t"><a href="#" @click.prevent="seek(p.start)">{{ fmtTime(p.start) }}</a></td>
                    <td v-if="qa.srtEn" class="en">{{ p.en }}</td>
                    <td class="zh" @mouseup="onSelect($event, { t: p.start, line: null })">{{ p.zh }}</td>
                    <td class="cm">
                      <q-btn v-if="cueMatches[i]?.length" flat round dense size="sm" icon="bookmark"
                        :color="cueMatches[i].some((m) => m.kind === 'exact') ? 'positive' : 'warning'">
                        <q-menu anchor="bottom right" self="top right">
                          <q-list dense style="max-width: 420px">
                            <q-item v-for="m in cueMatches[i]" :key="m.memory.id">
                              <q-item-section>
                                <q-item-label>
                                  <span class="qa-orig">{{ m.found }}</span> → <b>{{ m.memory.replacement }}</b>
                                </q-item-label>
                                <q-item-label caption>
                                  {{ m.kind === 'exact' ? 'Agreed change' : (m.found === m.memory.original ? 'Agreed in a different context: check it fits' : `Similar to an agreed change (${m.memory.original}): check it`) }}
                                  <template v-if="fromItem(m.memory)"> · from {{ fromItem(m.memory) }}</template>
                                </q-item-label>
                                <q-item-label v-if="m.memory.context" caption class="text-italic">“{{ m.memory.context }}”</q-item-label>
                              </q-item-section>
                              <q-item-section side>
                                <q-btn v-close-popup unelevated dense no-caps size="sm" color="primary"
                                  :label="m.kind === 'exact' ? 'Suggest it' : 'Check & suggest'" :disable="busy" @click="useMatch(m, { t: p.start, line: null })" />
                              </q-item-section>
                            </q-item>
                          </q-list>
                        </q-menu>
                      </q-btn>
                      <q-icon v-else-if="commentedCues.has(i)" name="chat_bubble" size="14px" color="warning" />
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </q-card>
        </template>

        <q-card v-else flat bordered class="qa-doc" @scroll="clearPick">
          <div v-if="text === null" class="q-pa-md text-grey-7">Loading…</div>
          <q-banner v-if="text !== null && !qa.pathEn" dense class="bg-orange-1 text-black text-caption">No English version found: showing the Mandarin only.</q-banner>
          <table v-if="text !== null" class="doclines qa-doctable">
            <thead v-if="enCells">
              <tr><th class="ln" /><th>English</th><th>中文</th><th class="cm" /></tr>
            </thead>
            <tbody>
              <tr v-for="(l, i) in lines" :id="`L${i + 1}`" :key="i" class="qa-line"
                :class="{ selected: selectedLine === i + 1, commented: commentedLines.has(i + 1) }"
                @click="clickLine(i + 1)">
                <td class="ln">{{ i + 1 }}</td>
                <td v-if="enCells && enCells[i]" :rowspan="enCells[i]!.span" class="en" @click.stop>{{ enCells[i]!.text }}</td>
                <td @mouseup="onSelect($event, { t: null, line: i + 1 })">{{ l || ' ' }}</td>
                <td class="cm">
                  <q-btn v-if="lineMatches[i]?.length" flat round dense size="sm" icon="bookmark" @click.stop
                    :color="lineMatches[i].some((m) => m.kind === 'exact') ? 'positive' : 'warning'">
                    <q-menu anchor="bottom right" self="top right">
                      <q-list dense style="max-width: 420px">
                        <q-item v-for="m in lineMatches[i]" :key="m.memory.id">
                          <q-item-section>
                            <q-item-label><span class="qa-orig">{{ m.found }}</span> → <b>{{ m.memory.replacement }}</b></q-item-label>
                            <q-item-label caption>
                              {{ m.kind === 'exact' ? 'Agreed change' : (m.found === m.memory.original ? 'Agreed in a different context: check it fits' : `Similar to an agreed change (${m.memory.original}): check it`) }}
                              <template v-if="fromItem(m.memory)"> · from {{ fromItem(m.memory) }}</template>
                            </q-item-label>
                            <q-item-label v-if="m.memory.context" caption class="text-italic">“{{ m.memory.context }}”</q-item-label>
                          </q-item-section>
                          <q-item-section side>
                            <q-btn v-close-popup unelevated dense no-caps size="sm" color="primary"
                              :label="m.kind === 'exact' ? 'Suggest it' : 'Check & suggest'" :disable="busy" @click="useMatch(m, { t: null, line: i + 1 })" />
                          </q-item-section>
                        </q-item>
                      </q-list>
                    </q-menu>
                  </q-btn>
                  <q-icon v-else-if="commentedLines.has(i + 1)" name="chat_bubble" size="14px" color="warning" />
                </td>
              </tr>
            </tbody>
          </table>
        </q-card>
        <div v-if="qa.type !== 'video'" class="text-caption text-grey-7 q-mt-xs">
          Click a line to attach your comment to it, or select wording to suggest a change.
          <template v-if="matchCount"> {{ matchCount }} line{{ matchCount === 1 ? '' : 's' }} marked <q-icon name="bookmark" /> have agreed changes.</template>
        </div>
      </div>

      <!-- verdict and comments -->
      <div class="col-12 col-md-4">
        <q-card flat bordered class="q-mb-md">
          <q-card-section class="q-pb-sm">
            <div class="row items-center gap-sm">
              <div class="text-subtitle2">QA status</div>
              <StateChip :kind="QA_STATUS[qa.status].kind" :label="QA_STATUS[qa.status].label" :icon="QA_STATUS[qa.status].icon" />
            </div>
            <div v-if="qa.statusAt" class="text-caption text-grey-7 q-mt-xs">by {{ qa.statusBy }} · {{ fmtAgo(qa.statusAt, beacon.now) }}</div>
          </q-card-section>
          <q-card-actions class="q-pt-none">
            <q-btn unelevated no-caps color="positive" icon="check" label="Approve" :loading="busy"
              :outline="qa.status !== 'approved'" @click="setStatus('approved')" />
            <q-btn unelevated no-caps color="warning" icon="edit_note" label="Changes needed" :loading="busy"
              :outline="qa.status !== 'changes_needed'" @click="setStatus('changes_needed')" />
            <q-btn v-if="qa.status !== 'to_review'" flat dense no-caps size="sm" label="Reset" :disable="busy" @click="setStatus('to_review')" />
          </q-card-actions>
        </q-card>

        <q-card flat bordered>
          <q-card-section class="row items-center q-pb-none">
            <div class="text-subtitle2">Comments</div>
            <q-space />
            <q-toggle v-if="resolvedCount" v-model="showResolved" dense size="sm" :label="`Show resolved (${resolvedCount})`" class="text-caption" />
          </q-card-section>

          <q-list separator class="qa-comments">
            <q-item v-if="!comments.length">
              <q-item-section class="text-grey-7">No comments yet.</q-item-section>
            </q-item>
            <q-item v-for="c in comments" :key="c.id" :class="{ 'qa-resolved': c.resolved }">
              <q-item-section>
                <q-item-label class="row items-center gap-xs">
                  <StateChip v-if="c.kind === 'suggestion'" kind="info" label="Suggestion" icon="lightbulb" />
                  <q-chip v-if="c.anchorT !== null || c.anchorLine !== null" dense square clickable size="12px" icon="my_location"
                    color="primary" text-color="white" class="q-ma-none" @click="jump(c)">
                    {{ c.anchorT !== null ? fmtTime(c.anchorT) : `line ${c.anchorLine}` }}
                  </q-chip>
                  <span class="text-caption text-grey-7">{{ c.by }} · {{ fmtAgo(c.at, beacon.now) }}</span>
                  <q-chip v-if="c.via === 'claude'" dense square size="sm" color="deep-purple-1" text-color="deep-purple-9" icon="smart_toy"
                    class="q-ml-xs">via Claude<q-tooltip>Written by Claude on {{ c.by }}'s behalf</q-tooltip></q-chip>
                  <StateChip v-if="c.earlierVersion" kind="warn" label="Earlier version" icon="history">
                    <q-tooltip>Written before this {{ qa?.type === 'video' ? 'video was composed again' : 'file was last changed' }}: check it still applies{{ c.anchorT !== null || c.anchorLine !== null ? ', and that its position still points at the right place' : '' }}.</q-tooltip>
                  </StateChip>
                </q-item-label>
                <q-item-label v-if="c.original" class="qa-body q-mt-xs"><span class="qa-orig">{{ c.original }}</span> → <b>{{ c.body }}</b></q-item-label>
                <q-item-label v-else class="qa-body q-mt-xs">{{ c.body }}</q-item-label>
                <q-item-label v-if="c.resolved" caption>Resolved by {{ c.resolvedBy }} · {{ fmtAgo(c.resolvedAt, beacon.now) }}</q-item-label>
                <q-item-label v-if="rememberedBy.get(c.id)" caption class="text-positive">
                  <q-icon name="bookmark" /> Remembered by {{ rememberedBy.get(c.id)!.by }}
                </q-item-label>
              </q-item-section>
              <q-item-section side top>
                <div class="row no-wrap">
                  <q-btn v-if="c.original && !rememberedBy.get(c.id)" flat round dense size="sm" icon="bookmark_add" :disable="busy" @click="remember(c)">
                    <q-tooltip>Remember this change: offer the same wording wherever “{{ c.original }}” appears again</q-tooltip>
                  </q-btn>
                  <q-btn flat round dense size="sm" :icon="c.resolved ? 'undo' : 'done'" :disable="busy" @click="resolve(c)">
                    <q-tooltip>{{ c.resolved ? 'Reopen' : 'Mark resolved' }}</q-tooltip>
                  </q-btn>
                  <q-btn v-if="c.mine" flat round dense size="sm" icon="delete_outline" :disable="busy" @click="remove(c)">
                    <q-tooltip>Delete</q-tooltip>
                  </q-btn>
                </div>
              </q-item-section>
            </q-item>
          </q-list>

          <q-separator />
          <q-card-section>
            <q-btn-toggle v-model="kind" dense no-caps unelevated size="sm" toggle-color="primary" color="grey-2" text-color="black" class="q-mb-sm"
              :options="[{ label: 'Comment', value: 'comment', icon: 'chat_bubble_outline' }, { label: 'Suggestion', value: 'suggestion', icon: 'lightbulb' }]"
              @update:model-value="(v: QaCommentKind) => v === 'comment' && clearOriginal()" />
            <div v-if="original" class="row items-center no-wrap q-mb-xs text-caption">
              <span class="text-grey-7 q-mr-xs">Replace</span>
              <span class="qa-orig ellipsis">{{ original }}</span>
              <span class="text-grey-7 q-ml-xs">with:</span>
              <q-space />
              <q-btn flat round dense size="xs" icon="close" @click="clearOriginal"><q-tooltip>Not replacing selected wording</q-tooltip></q-btn>
            </div>
            <q-input ref="composer" v-model="draft" outlined autogrow type="textarea" :input-style="{ minHeight: '72px' }"
              :placeholder="original ? 'The new wording…' : kind === 'suggestion' ? 'Suggest a better wording or translation…' : 'What needs attention?'"
              @keydown.ctrl.enter="addComment" @keydown.meta.enter="addComment" />
            <div class="row items-center q-mt-sm">
              <q-checkbox v-if="anchorLabel" v-model="anchor" dense size="sm" :label="`Attach ${anchorLabel}`" />
              <span v-else class="text-caption text-grey-7">General comment (click a line to attach it)</span>
              <q-space />
              <q-btn unelevated no-caps color="primary" label="Add" :disable="!draft.trim()" :loading="busy" @click="addComment" />
            </div>
          </q-card-section>
        </q-card>

        <q-card flat bordered class="q-mt-md">
          <q-expansion-item dense icon="bookmarks" :label="`Agreed changes (${memory.length})`"
            caption="Offered wherever the same wording appears, across the course">
            <q-list dense separator class="qa-comments">
              <q-item v-if="!memory.length">
                <q-item-section class="text-grey-7 text-caption">None yet. Use <q-icon name="bookmark_add" /> on a suggestion once it is agreed.</q-item-section>
              </q-item>
              <q-item v-for="m in memory" :key="m.id">
                <q-item-section>
                  <q-item-label><span class="qa-orig">{{ m.original }}</span> → <b>{{ m.replacement }}</b></q-item-label>
                  <q-item-label v-if="m.context" caption class="text-italic">“{{ m.context }}”</q-item-label>
                  <q-item-label caption>{{ m.by }} · {{ fmtAgo(m.at, beacon.now) }}<template v-if="m.item"> · {{ m.item.replace(/^\w+:/, '') }}</template></q-item-label>
                </q-item-section>
                <q-item-section side>
                  <q-btn flat round dense size="sm" icon="delete_outline" :disable="busy" @click="forget(m)"><q-tooltip>Forget</q-tooltip></q-btn>
                </q-item-section>
              </q-item>
            </q-list>
          </q-expansion-item>
        </q-card>
      </div>
    </div>

    <!-- floating Suggest for selected Mandarin wording -->
    <q-btn v-if="pick" unelevated dense no-caps size="sm" color="primary" icon="lightbulb" label="Suggest" class="qa-pick"
      :style="{ left: `${pick.x}px`, top: `${pick.y}px` }" @mousedown.stop.prevent @click="suggestPick" />
  </q-page>
</template>

<style scoped>
.qa-video { width: 100%; display: block; background: #000; max-height: 60vh; }
.qa-marks { position: relative; height: 12px; margin: 0 12px; }
.qa-mark { position: absolute; top: 2px; width: 8px; height: 8px; margin-left: -4px; border-radius: 50%; background: var(--q-warning); cursor: pointer; }
.qa-mark.mark-suggestion { background: var(--q-info); }
.qa-mark.mark-earlier { opacity: .4; }
.qa-cues { max-height: 40vh; overflow: auto; position: relative; }
.qa-cuetable { width: 100%; border-collapse: collapse; }
.qa-cuetable th, .qa-doctable th { position: sticky; top: 0; background: #fff; text-align: left; font-weight: 500; font-size: 12px; padding: 4px 8px; z-index: 1; }
:global(.body--dark) .qa-cuetable th, :global(.body--dark) .qa-doctable th { background: var(--q-dark); }
.qa-cuetable td { padding: 4px 8px; vertical-align: top; border-top: 1px solid var(--line-2); }
.qa-cuetable .t { width: 56px; white-space: nowrap; font-size: 12px; }
.qa-cuetable .en { width: 45%; opacity: .8; }
.qa-cuetable .zh { user-select: text; cursor: text; }
.qa-cuetable .cm, .qa-line td.cm { width: 32px; text-align: center; }
.qa-cue.active { background: rgba(25, 118, 210, .12); }
.qa-cue.commented .zh { background: rgba(242, 192, 55, .15); }
.qa-doc { max-height: 75vh; overflow: auto; }
.qa-doctable { width: 100%; border-collapse: collapse; }
.qa-doctable td.en { width: 45%; white-space: pre-wrap; vertical-align: top; cursor: auto; background: var(--panel-2); border-right: 1px solid var(--line-2); }
.qa-line { cursor: pointer; }
.qa-line:hover { background: var(--panel-2); }
.qa-line.commented { background: rgba(242, 192, 55, .15); }
.qa-line.selected { background: rgba(25, 118, 210, .15); }
.qa-comments { max-height: 50vh; overflow: auto; }
.qa-body { white-space: pre-wrap; }
.qa-orig { text-decoration: line-through; color: var(--q-negative); }
.qa-resolved { opacity: .55; }
.qa-pick { position: fixed; transform: translateX(-50%); z-index: 3000; }
</style>
