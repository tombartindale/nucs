<script setup lang="ts">
// A module's assessment briefs in one place: edit each one (its cover details are in its
// front matter), make the PDFs and download them, English and Mandarin. Each PDF opens with
// the university cover table and ends with the programme's policy text (Admin screen).
import { computed, ref } from 'vue';
import type { JobSummary } from '@beacon/shared';
import { api, fileUrl } from '@/api';
import { confirm } from '@/composables/confirm';
import { plural } from '@/format';
import { useBeacon } from '@/stores/beacon';

const open = defineModel<boolean>({ default: false });
const props = defineProps<{ module: string }>();
const beacon = useBeacon();
const making = ref(false);

const docs = computed(() => beacon.status?.summary.modules[props.module]?.documents || []);
const zhPath = (p: string) => p.replace(/\.md$/, '.zh.md');
const ASSIGNMENT_RE = /\/assignment-(\d+)\.md$/;
const briefs = computed(() => docs.value
  .filter((d) => ASSIGNMENT_RE.test(d.path) && d.exists)
  .map((d) => ({ ...d, n: Number(ASSIGNMENT_RE.exec(d.path)![1]),
    zh: docs.value.find((z) => z.path === zhPath(d.path) && z.exists) ?? null }))
  .sort((a, b) => a.n - b.n));
// Most modules have one assessment: number them only when there are more.
const label = (n: number) => (briefs.value.length > 1 ? `Assessment ${n}` : 'The assessment');
const nextBrief = computed(() => `${props.module}/assignment-${Math.max(0, ...briefs.value.map((b) => b.n)) + 1}.md`);
const needPdfs = computed(() => briefs.value.some((b) => [b, b.zh].some((d) => d?.pdf && (!d.pdf.exists || d.pdf.stale))));

type Pdf = { path: string; exists: boolean; stale: boolean | null } | null | undefined;
function pdfState(pdf: Pdf): { label: string; color: string } {
  if (!pdf?.exists) return { label: 'Not made yet', color: 'grey-6' };
  if (pdf.stale) return { label: 'Out of date', color: 'warning' };
  return { label: 'Up to date', color: 'positive' };
}

async function makePdfs() {
  making.value = true;
  try {
    const job = await beacon.runJob('docpdf', [props.module], {});
    const done = await beacon.awaitJob(job.id);
    if (done.state === 'done') beacon.toast('PDFs made. Download them below.');
    else beacon.toast('Some PDFs could not be made; see Jobs.', true);
  } finally {
    making.value = false;
  }
}

async function deleteBrief(b: { path: string; n: number; zh: unknown }) {
  const name = b.path.split('/')[1];
  const ok = await confirm({
    title: `Delete ${label(b.n)}?`,
    ok: 'Delete', danger: true,
    lines: [
      { text: `This removes ${name}${b.zh ? ` and its Mandarin translation, ${zhPath(name)}` : ''}, and their PDFs.`, strong: name },
      `The text is kept in ${props.module}/.history/, but it no longer appears in the app, in translation batches or in exports.`,
      'Other briefs keep their numbers.',
    ],
  });
  if (!ok) return;
  try {
    const job = await api<JobSummary>(`/api/moddoc/delete?path=${encodeURIComponent(b.path)}`, { body: {} });
    beacon.trackJob(job);
    const done = await beacon.awaitJob(job.id);
    if (done.state === 'done') beacon.toast(`Deleted ${label(b.n)}.`);
    else beacon.toast(`${label(b.n)} could not be deleted; see Jobs.`, true);
  } catch (e) {
    beacon.toast((e as Error).message, true);
  }
}
</script>

<template>
  <q-dialog v-model="open">
    <q-card style="width: 720px; max-width: 95vw">
      <q-card-section class="row items-center q-pb-none">
        <div class="text-h6">Assessments · {{ module }}</div>
        <q-space />
        <q-btn flat round dense icon="close" v-close-popup />
      </q-card-section>

      <q-card-section class="text-body2 text-grey-8">
        <ol class="q-my-none q-pl-md">
          <li><b>Edit</b> each brief. Its cover details (year, tutor, dates, weighting) are the lines at the top, between the <code>---</code> markers.</li>
          <li><b>Make PDFs.</b> Each opens with the university cover table and the outcomes it addresses, and ends with the
            <router-link v-if="beacon.boot?.admin" to="/admin" @click="open = false">policy text</router-link><span v-else>programme's policy text (set by an administrator)</span>.</li>
          <li><b>Download</b> the PDFs to publish them.</li>
        </ol>
      </q-card-section>

      <q-card-section class="row q-gutter-sm q-pt-none">
        <q-btn unelevated no-caps color="primary" icon="picture_as_pdf" label="Make PDFs" :loading="making"
          :disable="!briefs.length" @click="makePdfs">
          <q-tooltip>Makes any PDF that is missing or out of date</q-tooltip>
        </q-btn>
        <q-btn outline no-caps icon="add" label="Add assessment brief" :to="`/edit-doc/${nextBrief}`" @click="open = false" />
        <q-chip v-if="needPdfs && !making" dense color="warning" text-color="black" icon="info">Some PDFs need making</q-chip>
      </q-card-section>

      <q-separator />

      <q-card-section v-if="!briefs.length" class="text-grey-7">No assessment briefs yet.</q-card-section>
      <q-list v-else separator>
        <q-item v-for="b in briefs" :key="b.path" class="q-py-md">
          <q-item-section>
            <q-item-label class="row items-center q-gutter-x-sm">
              <span class="text-subtitle1">{{ label(b.n) }}</span>
              <q-badge v-if="b.errors" color="negative">{{ plural(b.errors, 'error') }}</q-badge>
              <q-badge v-if="b.warnings" color="warning" text-color="black">{{ plural(b.warnings, 'warning') }}</q-badge>
              <q-badge v-if="b.zh?.translation_stale" color="warning" text-color="black" label="Mandarin out of date">
                <q-tooltip>The English changed after it was translated. Send it to the translator again.</q-tooltip>
              </q-badge>
            </q-item-label>
            <div class="row q-gutter-sm q-mt-xs">
              <q-btn flat dense no-caps icon="edit" label="Edit" :to="`/edit-doc/${b.path}`" @click="open = false" />
              <q-btn v-if="b.zh" flat dense no-caps icon="translate" label="Edit Mandarin" :to="`/edit-doc/${b.zh.path}`" @click="open = false" />
              <q-btn flat dense no-caps icon="delete" color="negative" label="Delete" @click="deleteBrief(b)" />
            </div>
          </q-item-section>
          <q-item-section side top style="min-width: 260px">
            <template v-for="[lang, d] in ([['English', b], ['Mandarin', b.zh]] as const)" :key="lang">
              <div class="row items-center no-wrap q-gutter-x-sm q-mb-xs">
                <span class="text-caption text-grey-8" style="width: 64px">{{ lang }}</span>
                <template v-if="d">
                  <q-icon name="circle" size="10px" :color="pdfState(d.pdf).color" />
                  <span class="text-caption">{{ pdfState(d.pdf).label }}</span>
                  <q-space />
                  <q-btn v-if="d.pdf?.exists" dense outline no-caps size="sm" icon="download" label="PDF"
                    :href="fileUrl(d.pdf.path, null, `download=${module}-${d.pdf.path.split('/').pop()}`)" />
                </template>
                <span v-else class="text-caption text-grey-6">Not translated yet</span>
              </div>
            </template>
          </q-item-section>
        </q-item>
      </q-list>
    </q-card>
  </q-dialog>
</template>
