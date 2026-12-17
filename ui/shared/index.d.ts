// Types shared by the server and the app. Envelopes are generated from `bcn schema`
// (envelopes.gen.d.ts); everything else here is the UI's own HTTP API, which is the
// contract between the two halves (spec §2.3).
import type {
  BcnCodesEnvelope, BcnDiagnosticsEnvelope, BcnDoceditEnvelope, BcnDoctorEnvelope, BcnEditEnvelope, BcnIntakeEnvelope, BcnReviewEnvelope,
  BcnShowEnvelope, BcnStatusEnvelope, BcnSyncEnvelope, BcnTransferEnvelope, BcnTranslationEnvelope,
} from './envelopes.gen.js';

export * from './envelopes.gen.js';

// -- pieces of envelopes, named ---------------------------------------------------------------
// Where bcn's schema leaves an object open ({}), the shape is spelled out here from real output.
export type Lang = 'en' | 'zh';
export type Level = 'error' | 'warn' | 'info';
type GenDiagnostic = BcnStatusEnvelope['diagnostics'][number];
export type DiagnosticCode = GenDiagnostic['code'];
/** Per-code extras. Only the fields the UI reads are named. */
export interface DiagnosticData {
  fingerprint?: string;
  acknowledged?: { by?: string; at?: string; note?: string } | null;
  step?: string;
  document?: boolean;
  time?: number | null;
  // CUE_MISTRANSCRIPTION
  id?: string; slide?: number; cue?: number | null; script?: string; srt?: string;
  review?: { decision: 'accept' | 'correct'; text?: string; by?: string; at?: string } | null;
  [k: string]: unknown;
}
export type Diagnostic = Omit<GenDiagnostic, 'data'> & { data?: DiagnosticData };
export interface Blocker { code: string; message: string; file?: string | null; step?: string }
// `draft` is only ever non-null for compose: whether its last fresh run was `--draft` (a
// preview, not delivered — see Step.delivered in state.py), so a draft run can be `ok` and
// `fresh` while `next` still points back at compose until a non-draft run exists.
export interface StepState { exists: boolean; ok: boolean | null; fresh: boolean | null; time: string | null; skipped: boolean | null; draft: boolean | null;
  /** This step's own findings (not-ready refusals excluded); null if it has not run. */
  counts: { error: number; warn: number } | null;
  /** cues only: set when its run failed on slide timings alone (subtitles and translation can go
   *  ahead, a full compose cannot) - how many slides need a break placed (0: a hand-set time is invalid). */
  slides_to_place: number | null }
type GenTopic = BcnStatusEnvelope['results'][number];
export type LangState = Omit<NonNullable<GenTopic['en']>, 'blockers' | 'steps'> & {
  stage: string; stage_index: number; stages: string[]; stale: boolean; stale_steps: string[]; blocked: boolean;
  blockers: Blocker[]; next: string | null; complete: boolean; diagnostics: Record<Level, number>;
  steps: Record<string, StepState>;
};
export interface StatusArtifact {
  key: string; path: string; lang: Lang | null; kind: string; exists: boolean; bytes: number | null;
  mtime: string | null; hydration: 'local' | 'cloud' | 'partial' | 'unknown'; stale: boolean | null; count?: number;
}
export type TopicMark = 'filmed' | 'edited';
export type TopicStatus = Omit<GenTopic, 'en' | 'zh' | 'artifacts' | 'outcomes' | 'slide_images'> & {
  module: string; unit: string; code: string; path: string; title: string; minutes: number | null; outcomes: string[];
  has_dir: boolean; hydration: StatusArtifact['hydration']; unreviewed_mistranscriptions: number;
  /** Progress ticked off by hand (bcn mark) before the editor's files arrive. Not stages. */
  marks: Partial<Record<TopicMark, { by: string; at: string }>>;
  en: LangState; zh: LangState; artifacts: StatusArtifact[];
  /** The images the English slides show (assets/…), and whether each has a Mandarin version.
   *  `text`: a diagram drawn as SVG with live text, translated as words (diagrams.md), not edited. */
  slide_images: Array<{ path: string; translated: boolean; text?: boolean;
    /** It must have a Mandarin version before the Mandarin slides are finished: every image
     *  but an SVG diagram whose words are all figures (a no-words image is returned unchanged). */
    needed?: boolean }>;
};
/** A unit quiz (activity.md with type: quiz) and its QTI package from bcn qti. */
export interface QuizInfo { questions: number; package: string; exists: boolean; stale: boolean | null }
/** A document's printed PDF: course-map.md from bcn coursemap, or an assignment-N.md /
 * activity.md (and its .zh.md translation, once made) from bcn docpdf. */
export interface DocPdfInfo { path: string; exists: boolean; stale: boolean | null }
export interface ModuleDocument {
  path: string; exists: boolean; errors: number; warnings: number; quiz: QuizInfo | null; pdf: DocPdfInfo | null;
  /** A .zh.md only: the English has changed since it was translated. null when there is no
   *  record of the English it was made from (translated before the record was kept). */
  translation_stale?: boolean | null;
}
export interface ModuleSummary {
  topics: number; units: string[]; en: Record<string, number>; zh: Record<string, number>; complete: Record<Lang, number>;
  blocked: number; stale: number; cloud: number; diagnostics: Record<Level, number>; unreviewed: number;
  course_map: boolean; documents: ModuleDocument[];
  /** Additional documents (extra-<name>.md in the module or a unit): only translated, never checked or delivered. */
  extras?: Array<{ path: string; translated: boolean; /** As ModuleDocument.translation_stale. */ stale?: boolean | null }>;
  errors: number; title: string; unit_titles: Record<string, string>;
  /** The module's reading list (bcn readinglist), null if there's no course-map.md to build it from. */
  reading_list: DocPdfInfo | null;
  /** The module's Claude Project pack (bcn project). */
  claude_project: ClaudeProjectInfo | null;
}
/** A module's Claude Project pack: the instructions and templates for the module leader's Project.
 *  `stale` once authoring/ has changed since it was made, so the Project needs updating. */
export interface ClaudeProjectInfo {
  exists: boolean; path: string; zip: string; version: string | null; current: string | null; stale: boolean | null;
  generated: string | null; units: number | null; title: string | null;
}
/** POST /api/modules (admin only). */
export interface NewModuleRequest { code: string; title?: string; units?: number }
/** GET /api/theme: whether a custom theme (themes/custom/) has been uploaded and/or activated. */
export interface ThemeStatus { uploaded: boolean; active: boolean; files: string[] }
export interface StatusSummary {
  topics: number; complete: Record<Lang, number>; blocked: number; stale: number; cloud: number; cloud_share: number;
  unreviewed: number; diagnostics: Record<Level, number>; modules: Record<string, ModuleSummary>;
}
export type StatusEnvelope = Omit<BcnStatusEnvelope, 'results' | 'summary' | 'diagnostics'> & {
  results: TopicStatus[]; summary: StatusSummary; diagnostics: Diagnostic[];
};
export type DiagnosticsEnvelope = Omit<BcnDiagnosticsEnvelope, 'outstanding' | 'diagnostics' | 'counts'> & {
  outstanding: Diagnostic[]; diagnostics: Diagnostic[]; counts: Record<Level, number>;
};
export interface DoctorTool { topic: string; ok: boolean; skipped: boolean; pinned?: string; found?: string | null; path?: string | null }
export type DoctorEnvelope = Omit<BcnDoctorEnvelope, 'results' | 'diagnostics'> & { results: DoctorTool[]; diagnostics: Diagnostic[] };
export interface CodeInfo { code: string; level: Level; area: string; description: string }
export interface SyncPlanItem {
  module: string; local: string; remote: string; action: 'copy' | 'conflict' | 'one_side' | 'check' | 'failed' | 'in_sync' | string;
  reason: string; bytes: number | null; cloud: boolean;
}
export type SyncEnvelope = Omit<BcnSyncEnvelope, 'plan' | 'counts' | 'diagnostics' | 'ignored' | 'remote' | 'last_pull' | 'last_push' | 'direction' | 'dry_run'> & {
  direction?: 'pull' | 'push'; dry_run?: boolean; remote?: string | null; plan?: SyncPlanItem[];
  counts?: Record<string, number>; ignored?: string[]; last_pull?: string | null; last_push?: string | null;
  diagnostics: Diagnostic[];
};
/** Any envelope: what a job stores, whatever the command. */
export interface AnyEnvelope {
  tool: string; schema: number; target: string; ok: boolean; cancelled?: boolean; started: string; duration_ms: number;
  results: Array<{ topic: string; ok: boolean; skipped: boolean; [k: string]: unknown }>;
  artifacts: Array<{ path: string; kind: string; bytes: number; sha256: string }>;
  diagnostics: Diagnostic[];
  [k: string]: unknown;
}
/** What the backend adds to every envelope it passes on from a query. */
export type Queried<T> = T & { exit_code: number };

// -- bcn show: its schema leaves these open, so they are spelled out here from real output ------
export interface ShowSlide {
  index: number; title: string; line: number; content_html: string; narration: string; paragraphs: string[];
  words: number; running_words: number; words_ok: boolean;
  /** The images on the slide: path from the programme root (KV7015/U01/T01/assets/x.png), alt text as written. */
  images: Array<{ alt: string; path: string }>;
}
export interface ShowScript {
  front: { topic_id?: string; title?: string; minutes?: string | number; lang?: string; [k: string]: unknown };
  slides: ShowSlide[];
  words: number; target_words: number; range: [number, number]; words_ok: boolean;
  words_per_minute: number; narration_limits: [number, number];
}
export interface ShowCue {
  slide: number; time: number; confidence: number | null; source: 'auto' | 'manual' | string; reason?: string | null;
}
export interface RenderFlag { level: Level; message: string }
export interface ShowRenderLang { slides: string[]; flagged: Record<string, RenderFlag[]>; pdf: string | null }
export interface ShowRender {
  en?: ShowRenderLang; zh?: ShowRenderLang;
  theme: { name: string; width: number; height: number; safe_bottom: number } | null;
}
export interface ShowMedia {
  master: string | null;
  draft: Record<Lang, string | null>;
  draft_offset: Record<Lang, number>;
  subtitles: Record<Lang, string | null>;
}
export interface ShowResult {
  topic: string; ok: boolean; skipped: boolean;
  en: ShowScript | null; zh: ShowScript | null;
  cues: ShowCue[]; cue_threshold: number; render: ShowRender; media: ShowMedia;
  review: { cue_overrides: Record<string, unknown>; transcripts: Record<string, unknown> };
}
export type ShowEnvelope = Omit<BcnShowEnvelope, 'results'> & { results: ShowResult[] };

// -- the UI's own records ------------------------------------------------------------------------
export interface Prefs {
  operator: string;
  jobs: number;               // passed through to bcn --jobs
  parallel_jobs: number;      // queue jobs running at once (never two on the same topic)
  theme: string;              // empty: let bcn resolve it
  poll_seconds: number;
  module_columns: Record<Lang, boolean>;
  topic_layout: 'side' | 'stacked';
  routing: Record<string, Routing>;          // command -> where it runs (see RunnersResponse.remote_commands)
  routing_labels: Record<string, string[]>;  // command -> labels a runner must have to take it
}

/** local: the server's own worker. remote: a runner only (waits for one). auto: a runner when one is online. */
export type Routing = 'local' | 'remote' | 'auto';

export type JobState = 'queued' | 'running' | 'stalled' | 'done' | 'failed' | 'cancelled' | 'interrupted';
export type JobArgs = Record<string, string | number | boolean | string[]>;

/** A progress event from bcn's NDJSON on stderr, as bcn wrote it. */
export interface ProgressEvent {
  event: 'progress'; topic?: string; pct?: number; topic_pct?: number | null; item?: number; items?: number;
  message?: string; elapsed_ms?: number; eta_ms?: number; heartbeat?: boolean; [k: string]: unknown;
}
export interface BcnEvent { event: string; level?: Level; message?: string; cancelled?: boolean; [k: string]: unknown }

export interface JobSummary {
  id: number; command: string; label: string; targets: string[]; args: JobArgs; state: JobState;
  created: string; started: string | null; finished: string | null; by: string;
  exit_code: number | null; duration_ms: number | null;
  progress: ProgressEvent | null; target_index: number; target_count: number;
  last_event_age_ms: number | null; ok: boolean | null;
  pool: 'local' | 'remote';
  runner: string | null;      // the runner's name, once a runner has taken it
}
export interface JobDetail extends JobSummary {
  log: string[];              // NDJSON lines as received, plus the UI's own notes
  envelopes: AnyEnvelope[];   // exactly as bcn printed them, one per target
}

/** A machine that takes remote jobs (an administrator registers it; see deploy/RUNNER.md). */
export interface RunnerInfo {
  id: string; name: string; labels: string[]; commands: string[]; slots: number; version: string;
  protocol: number | null;
  /** Given jobs: on this server's runner protocol. False means it must be updated before it takes any. */
  compatible: boolean;
  created: string; last_seen: string | null; online: boolean; running: number;
}

// -- routes --------------------------------------------------------------------------------------
export interface RunnersResponse {
  runners: RunnerInfo[];
  remote_commands: string[];     // commands that can be routed to a runner at all
  server_version: string;
  server_protocol: number;
}
export interface RunnerTokenResponse { token: string; expires: string }
export interface BootResponse {
  root: string; prefs: Prefs; operator: string; warnings: string[]; admin: boolean;
  doctor: Queried<DoctorEnvelope> | null; codes: CodeInfo[]; status_version: number;
}
export type StatusResponse = Queried<StatusEnvelope> & { version: number; jobs_running: number };
export interface TopicResponse { show: Queried<ShowEnvelope> & { _status_version?: number }; status: TopicStatus | null }
export type TopicVerifyResponse = Queried<StatusEnvelope>;
export interface TopicSourceResponse { exists: boolean; text: string; sha256: string | null; path: string }
export interface TopicCheckRequest { text: string; lang: Lang }
export type TopicCheckResponse = Queried<BcnEditEnvelope>;
export interface TopicSaveRequest { text: string; lang: Lang; expect_sha?: string | null; overwrite?: boolean }
// A module document (course-map.md, a unit's activity.md, assignment-N.md), addressed by its
// path (e.g. "KV7016/course-map.md") rather than a topic id + language.
export interface ModDocSourceResponse { exists: boolean; text: string; sha256: string | null; path: string }
export interface ModDocCheckRequest { text: string }
export type ModDocCheckResponse = Queried<BcnDoceditEnvelope>;
export interface ModDocSaveRequest { text: string; expect_sha?: string | null; overwrite?: boolean }
export type DiagnosticsResponse = Queried<DiagnosticsEnvelope>;
export type ReviewResponse = Queried<BcnReviewEnvelope>;
export interface SyncResponse { pull: Queried<SyncEnvelope>; push: Queried<SyncEnvelope> }
export interface JobsResponse { jobs: JobSummary[] }
export interface CreateJobRequest { command: string; targets: string[]; args?: JobArgs }
export interface IntakeRequest { text: string; dry_run?: boolean; path?: string }
export interface TransferImportRequest { source: string; path?: string; dry_run?: boolean }

// -- delivery planning: backward-scheduled unit scripts/recording/editing, milestones, ICS, reminders ---
// Each unit's date is when its English subtitles must be in the system, ready for translation.
// Batched per unit, not per topic: production happens one unit at a time, every topic's
// script in it must be ready before its single recording session, and every topic in the
// unit is recorded together in that one session. Dates are working days (Mon-Fri).
/** One outstanding batch of work against one unit: writing the scripts still missing in
 *  it, recording it (every outstanding topic in the unit, in a single session), or the
 *  editor's day (edit, subtitles and their proofreading) the working day before the date. */
export interface UnitTask {
  unit: string; kind: 'scripts' | 'recording' | 'editing';
  topics: string[];          // the outstanding topic ids this batch covers
  estimatedMinutes: number;  // summed across topics; for 'recording' this is informational
                              // only — the task always costs exactly one working day; 0 for 'editing'
  deadline: string | null;
}
export type MilestoneKind = 'briefs_done' | 'recorded' | 'ready' | 'translated' | 'published';
/** One module-wide checkpoint: every topic reaching a given stage. dueDate is only
 *  projected for briefs_done/recorded/ready (backward-chained from, or equal to, each unit's
 *  own date); translated/published report current progress only, not a forecast. */
export interface Milestone { kind: MilestoneKind; done: boolean; remaining: number; dueDate: string | null }
/** One unit's own schedule: its agreed date (if set) and whether its own tasks fit
 *  before it, computed independently of every other unit's date. */
export interface UnitPlan {
  unit: string; deliveryDate: string | null;
  onTrack: boolean | null;   // null if this unit has no agreed date yet
  daysBehind: number;        // 0 if on track or no date set
}
export interface ModulePlanComputed {
  topicsTotal: number; topicsRecorded: number; topicsRemaining: number; topicsNotDrafted: number; topicsReady: number;
  onTrack: boolean | null;       // worst-unit-wins: null if no unit has a date set yet
  daysBehind: number;            // the worst (largest) daysBehind across all units
  units: UnitPlan[];             // one per unit, in course-map order
  milestones: Milestone[];       // always 5, in pipeline order — the producer's headline view
  tasks: UnitTask[];             // outstanding scripts/recording/editing batches, one per unit, in course-map order
}
export interface ModulePlanResponse {
  module: string; ownerName: string; ownerEmail: string; icsUrl: string;
  plan: ModulePlanComputed;
  /** Free-text production notes for the module; who last saved them, and when (null if never). */
  notes: string; notesBy: string; notesUpdated: string | null;
}
/** PUT /api/module/:name/notes. 409 (with the current ModulePlanResponse) if someone else
 *  saved after expectUpdated. */
export interface ModuleNotesRequest { notes: string; expectUpdated: string | null }
export interface ModulePlanRequest { ownerName?: string; ownerEmail?: string }
/** PUT /api/module/:name/plan/units/:unit — sets that one unit's own agreed date. */
export interface UnitPlanRequest { deliveryDate: string | null }
export interface ModulePlanRemindResponse { ok: true; sentTo: string }
/** The producer's cross-module view (GET /api/plans): milestones and the worst-unit-wins
 *  on-track rollup only, no topic-level task detail. */
export type PlansSummaryResponse = Record<string, {
  onTrack: boolean | null; daysBehind: number; units: UnitPlan[]; milestones: Milestone[];
}>;

// -- Mandarin QA review (GET/PUT /api/qa…) ---------------------------------------------------------
/** A reviewer's verdict on one QA item. Everything starts at to_review. */
export type QaStatus = 'to_review' | 'changes_needed' | 'approved';
export type QaCommentKind = 'comment' | 'suggestion';
/** One thing to QA: a topic's composed Mandarin video, or the Mandarin of a module document
 *  that goes to the translator. `item` is its key: 'video:KV7015-U01-T01', 'activity:KV7015/U01',
 *  'brief:KV7015/assignment-1', or 'extra:KV7015/extra-case-study' / 'extra:KV7015/U01/extra-notes'. */
export type QaItemType = 'video' | 'activity' | 'brief' | 'extra';
export interface QaItem {
  item: string; type: QaItemType;
  /** unit: null for a module-level brief or additional document. */
  module: string; unit: string | null; topic: string | null; title: string;
  /** The file reviewed (the .mp4 or the .zh.md). For a video, its Mandarin and English subtitles
   *  as compose took them (the built subtitle file, else the edit's master), on the edit's timeline,
   *  and srtOffset: the seconds to add to put them on the composed video's (its intro bumper). */
  path: string; srt: string | null; srtEn: string | null; srtOffset: number;
  /** For a document, the English it translates (null if there is none). */
  pathEn: string | null;
  mtime: string | null; stale: boolean;
  /** A document only: the English has changed since this Mandarin was translated, so it may
   *  need translating again (bcn status's translation_stale; false when unknown). */
  englishChanged: boolean;
  status: QaStatus; statusBy: string; statusAt: string | null;
  /** The file (or, for a document, its English) changed after someone approved it or asked for changes. */
  changedSinceReview: boolean;
  openComments: number; comments: number; lastActivity: string | null;
}
export interface QaComment {
  id: number; item: string; body: string; kind: QaCommentKind;
  /** Optional anchor: seconds into the video, or a line of the activity. */
  anchorT: number | null; anchorLine: number | null;
  by: string; at: string; resolved: boolean; resolvedBy: string | null; resolvedAt: string | null;
  /** Written by the signed-in user (so they may delete it). */
  mine: boolean;
  /** 'claude': written through Claude (the MCP endpoint) on that person's behalf. */
  via: 'claude' | null;
  /** A suggestion made by selecting text: the Mandarin wording it replaces (body is the new wording). */
  original: string | null;
  /** Written about an earlier version of the file: it has been re-composed or edited since, so the
   *  comment (and its anchor) may no longer apply. */
  earlierVersion: boolean;
}
/** An agreed change, remembered so the same wording can be offered wherever the phrase turns up again. */
export interface QaMemory {
  id: number; original: string; replacement: string;
  /** The English the phrase translated when it was agreed (a subtitle cue), to judge "same context". */
  context: string | null;
  item: string | null; commentId: number | null; by: string; at: string;
}
export interface QaListResponse { items: QaItem[] }
export interface QaItemResponse { item: QaItem; comments: QaComment[]; memory: QaMemory[] }
export interface QaMemoryResponse { memory: QaMemory[] }
export interface QaMemoryRequest { original: string; replacement: string; context?: string | null; item?: string | null; commentId?: number | null }
export interface QaStatusRequest { status: QaStatus }
export interface QaCommentRequest { body: string; kind?: QaCommentKind; anchorT?: number | null; anchorLine?: number | null; original?: string | null }
export interface QaResolveRequest { resolved: boolean }

/** A personal API token for Claude Desktop (GET/POST /api/tokens). The token itself only ever comes back from POST. */
export interface ApiTokenInfo { id: string; name: string; created: string; lastUsed: string | null }
export interface ApiTokensResponse { tokens: ApiTokenInfo[] }
export interface ApiTokenCreated { id: string; name: string; token: string }
/** GET /api/mcp/info: the MCP endpoint's address, and whether the Desktop extension is available to download. */
export interface McpInfoResponse { url: string; extension: boolean }

export interface ErrorResponse { error: string }

// Envelopes a job can carry, by command, for callers that know which one they ran.
export interface JobEnvelopes {
  intake: BcnIntakeEnvelope; translation: BcnTranslationEnvelope; transfer: BcnTransferEnvelope; edit: BcnEditEnvelope; sync: BcnSyncEnvelope;
}

// -- server-sent events on /api/events ----------------------------------------------------------
/** Sent once as `event: hello` when the stream opens. */
export interface HelloEvent { status_version: number }
export type ServerEvent =
  | { type: 'status'; version: number; reason: string; summary: StatusSummary | null | undefined }
  | { type: 'status-error'; error: string }
  | { type: 'job'; job: JobSummary }
  | { type: 'job-event'; job: number; target_index: number; target_count: number; event: BcnEvent }
  | { type: 'warnings'; warnings: string[] }
  /** A QA item's status or comments changed ('*': the agreed changes did): open QA screens refetch. */
  | { type: 'qa'; item: string }
  // Internal: tells a worker process to check for queued jobs now rather than on its next
  // poll. Carried over the same bus as browser-facing events for simplicity, but the
  // browser's SSE route ignores it (see server.ts's /api/events handler).
  | { type: 'job-wake' };
