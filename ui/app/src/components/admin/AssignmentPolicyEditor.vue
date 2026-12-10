<script setup lang="ts">
// The standard policy text bcn docpdf adds to the end of every assessment brief's PDF, in
// English and Mandarin. The Mandarin is translated by hand; this flags it when it is missing
// or older than the English.
import { computed, onMounted, ref, shallowRef } from 'vue';
import { api } from '@/api';
import { useBeacon } from '@/stores/beacon';

type Lang = 'en' | 'zh';
interface PolicyFile { text: string; sha256: string; mtime: number | null }
type Policy = Record<Lang, PolicyFile>;

const beacon = useBeacon();
const policy = shallowRef<Policy | null>(null);
const lang = ref<Lang>('en');
const text = ref<Record<Lang, string>>({ en: '', zh: '' });
const error = ref<string | null>(null);
const saving = ref(false);
const dirty = computed(() => !!policy.value && text.value[lang.value] !== policy.value[lang.value].text);

const zhWarning = computed(() => {
  const p = policy.value;
  if (!p || !p.en.text.trim()) return null;
  if (p.zh.mtime == null || !p.zh.text.trim()) return 'There is no Mandarin version yet, so Mandarin briefs end with the English text.';
  if (p.zh.mtime < (p.en.mtime ?? 0)) return 'The English has changed since the Mandarin was saved. Have the change translated.';
  return null;
});

async function load() {
  error.value = null;
  try {
    policy.value = await api<Policy>('/api/admin/assignment-policy');
    text.value = { en: policy.value.en.text, zh: policy.value.zh.text };
  } catch (e) { error.value = (e as Error).message; }
}

async function save() {
  if (!policy.value) return;
  const l = lang.value;
  saving.value = true;
  error.value = null;
  try {
    await api('/api/admin/assignment-policy', {
      method: 'PUT', body: { lang: l, text: text.value[l], sha256: policy.value[l].sha256 } });
    const other = text.value[l === 'en' ? 'zh' : 'en'];
    await load();
    text.value[l === 'en' ? 'zh' : 'en'] = other;
    beacon.toast('Policy text saved. Print the assessment briefs again to include it.');
  } catch (e) { error.value = (e as Error).message; }
  saving.value = false;
}

// The saved English, as assignment-policy.md, to send to the translator; the Mandarin they
// return is pasted into the Mandarin tab.
function downloadEnglish() {
  const url = URL.createObjectURL(new Blob([policy.value?.en.text ?? ''], { type: 'text/markdown;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = 'assignment-policy.md';
  a.click();
  URL.revokeObjectURL(url);
}

onMounted(load);
</script>

<template>
  <q-card flat bordered>
    <q-card-section class="row items-center">
      <div class="text-subtitle1 text-weight-medium">Assessment policy text</div>
      <q-space />
      <q-btn flat dense no-caps icon="download" label="Download English for translation"
        :disable="!policy?.en.text.trim()" @click="downloadEnglish">
        <q-tooltip>The saved English as assignment-policy.md. Paste the translation you get back into the Mandarin tab.</q-tooltip>
      </q-btn>
      <q-btn flat dense no-caps icon="refresh" label="Reload" :disable="saving" @click="load" />
    </q-card-section>
    <q-card-section class="text-caption text-grey-7 q-pt-none">
      Added to the end of every assessment brief's PDF, so authors don't copy it into their briefs.
      Use ## headings, **bold labels**, lists and tables, as in a brief. Leave it empty to add nothing.
    </q-card-section>
    <q-card-section class="q-pt-none">
      <q-tabs v-model="lang" dense no-caps align="left" active-color="primary" indicator-color="primary" class="q-mb-sm">
        <q-tab name="en" label="English" />
        <q-tab name="zh" label="Mandarin" />
      </q-tabs>
      <q-banner v-if="error" class="bg-negative text-white q-mb-sm" rounded dense>{{ error }}</q-banner>
      <q-banner v-if="zhWarning" class="bg-warning q-mb-sm" rounded dense>{{ zhWarning }}</q-banner>
      <q-input v-model="text[lang]" type="textarea" outlined autogrow :disable="!policy"
        input-style="min-height: 240px;" />
      <div class="row items-center q-gutter-sm q-mt-sm">
        <q-btn unelevated no-caps color="primary" icon="save" label="Save" :loading="saving" :disable="!dirty" @click="save" />
        <q-btn flat no-caps label="Discard changes" :disable="!dirty || saving" @click="text[lang] = policy?.[lang].text ?? ''" />
        <span v-if="dirty" class="text-caption text-grey-7">Unsaved changes</span>
      </div>
    </q-card-section>
  </q-card>
</template>
