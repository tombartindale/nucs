# NUCS workflow

Two applications, built from the specs in [spec/](spec/):

- **`bcn`** ([tooling/](tooling/)): an offline Python CLI that turns approved topic markdown, an edited video and its SRT into the delivery package for the partner. Specified in [spec/tooling-spec.md](spec/tooling-spec.md).
- **NUCS UI** ([ui/](ui/)): a local web app over `bcn`. It shows what is done, blocked and next across the whole programme, and runs `bcn` as jobs. Specified in [spec/ui-spec.md](spec/ui-spec.md).
- **NUCS in Claude Desktop** ([docs/claude-desktop.md](docs/claude-desktop.md)): an MCP endpoint and a one-click Claude Desktop extension, so Claude can read NUCS, help with Mandarin QA, and check and import module content.

The UI contains no pipeline logic. It calls `bcn` and renders the envelopes it returns.

## Setup (macOS, Apple Silicon)

```sh
brew install ffmpeg            # pinned to 7.1.x; bcn refuses other versions
nvm install 22                 # Node 22.22+; Marp is pinned to major 22 and the UI uses the same Node
scripts/setup.sh               # venv, pinned Marp (npm ci), pinned Chrome for Testing, the UI (npm ci, build), then bcn doctor
scripts/demo.sh /tmp/beacon-demo
ui/server/bin/beacon-ui --root /tmp/beacon-demo   # http://127.0.0.1:8420
```

Setup is the only step that uses the network. Pinned versions live in [tooling/bcn/tools.py](tooling/bcn/tools.py) and [tooling/node/package.json](tooling/node/package.json): Node 22, marp-cli 4.5.1, marp-core 4.4.0, puppeteer-core 24.43.1 (the version marp-cli itself uses), and Chrome for Testing 154.0.8037.57. `bcn doctor` checks all of them.

The demo leaves two things for a person to do, which shows the UI's main loop:
- **T02:** an edit cut across the break between slides 4 and 5, so the boundary could not be placed. Open the topic, watch the draft, and use **set to playhead** in the cue table.
- **T01:** two auto-caption mishearings ("Peek oh" for PICO, "like it" for Likert) wait in **Diagnostics → Mis-transcriptions**.

A sample Mandarin return is in `translation/returned/sample/`. Slide 5 is deliberately overloaded, so a Mandarin render fails with a safe-area violation.

Run the tests with `cd tooling && .venv/bin/python -m pytest` (bcn) and `cd ui && npm test` (UI backend).

## bcn

```
bcn validate|render|script|bumpers|cues|subtitles|compose|package|qa|status <path> [--lang en|zh] [--human] [--quiet] [--force] [--theme NAME] [--jobs N]
bcn show|diagnostics|review|intake|translation <path> ...   # used by the UI; see --help
bcn qti <unit|module|activity.md> [--force]                  # unit quizzes as QTI 2.1 packages for an LMS
bcn coursemap|docpdf|readinglist <module|unit|root> [--force] # course map / assignment-N.md and activity.md / reading list, as PDF(s)
bcn overview <module|root> [--force]                          # student-facing module overview from the course map → extra-module-overview.md (for translation)
bcn schema <tool> | bcn codes | bcn doctor
```

The CLI contract follows the spec:
- stdout carries exactly one JSON envelope.
- stderr carries NDJSON progress, with a heartbeat at least every 2 s.
- Each step writes its result to `build/<step>.json`.
- Outputs are written atomically, and a re-run skips any topic whose outputs are current.
- SIGINT stops cleanly.
- `status` never writes anything.

Exit codes are 0 OK, 1 validation, 2 usage, 3 missing input, 4 tool failure, and **5 cancelled**. The spec lists no code for cancellation, so 5 is an addition.

### Additions the spec implies but does not name

| Command | Why it exists |
| --- | --- |
| `show` | The topic page needs the parsed script (slides, narration, word counts), cues and media paths. The UI must not parse markdown, so bcn does it. |
| `diagnostics` | Collects every outstanding diagnostic from current step results, for the Diagnostics view. |
| `review` | Records accept/correct decisions on suspected mis-transcriptions in the topic's `review.json`. |
| `cues --set N=HH:MM:SS.mmm` | Places a boundary by hand when `cues` cannot. It is recorded in `review.json`. |
| `intake --from FILE` | The UI's paste box: identify, check against the course map, place, validate. It never overwrites a file that differs; it returns a diff instead. |
| `translation --export / --import` | The batch round trip: topics, plus any in-scope `assignment-N.md`/`activity.md` that has passed validate, ride along in the same zip. Export is all or nothing. Import runs `validate --lang zh` (and `subtitles --lang zh` for a topic) on the whole batch and lists everything to send back to the translator — for a quiz, that includes a changed correct answer or question count. |
| `docpdf <module|unit|root>` | Prints each in-scope `assignment-N.md`/`activity.md` (and its `.zh.md` translation, once made) to a PDF, the same way `coursemap` prints `course-map.md`. A quiz prints as its questions and options, correct answer marked. Every assignment brief ends with the programme's policy text (`assignment-policy.md` and its hand-translated `assignment-policy.zh.md` at the programme root, edited on the Admin screen); a Mandarin brief warns if its translation is missing or out of date. Every brief also opens with the university cover table (this run's dates, tutor and weighting, from the English brief's front matter) and the text of the module outcomes it addresses. |
| `doctor`, `codes` | Tool check and the full list of diagnostic codes. |

### Files in a topic folder

| Path | What |
| --- | --- |
| `topic.md`, `topic.zh.md`, `assets/` | Sources |
| `edit/master.mp4`, `edit/master.srt`, `edit/master.zh.srt` | From the editor; the Mandarin SRT comes from the translator |
| `review.json` | Human decisions: hand-placed cues and mis-transcription rulings. It is content, so it lives outside `build/`. |
| `translation.json` | Record of exports, which drives the Mandarin "out for translation" stage |
| `build/` | Step results, `slides/{en,zh}/`, `deck.{en,zh}.pdf`, `<id>.cues.csv`, `cues-report.json`, `subtitles/` (including the delivered sidecar SRT), `bumpers/`, `composed.{,zh.}mp4` (the delivered video), `draft.{,zh.}mp4` (`--draft` only, for checking) |
| `out/` | The delivery package, with `manifest.json` (and `manifest.zh.json`) |

**Freshness is judged by modification time.** Copy trees with `cp -Rp` or `rsync -a`. A plain `cp -R` makes everything look stale.

### Document formats (not defined by the spec, so defined here)

`course-map.md` has one `## Learning outcomes` list, then one `## Uxx Title` section per unit, each holding a table:

```markdown
## Learning outcomes

- **LO1** Formulate a focused, answerable research question.

## U01 Asking questions

| Topic | Title | Minutes | Outcomes |
| --- | --- | --- | --- |
| T01 | Turning a topic into a question | 12 | LO1 |
```

`assets.md` is a table with `Asset`, `Topic` and `Status` columns. Any status other than delivered, done, received, complete or closed counts as outstanding and blocks the listed topics.

`activity.md` and `assignment-*.md` are checked for their required headings and for `LOn` references the course map can resolve. The required headings are configurable in `programme.toml` under `[documents]`. Each has its own `.zh.md` translation, same as a topic's `topic.zh.md` — required headings for the Mandarin version are configured separately (`activity_headings_zh`/`assignment_headings_zh`, empty/unchecked by default), and a quiz's zh version is checked against the English for the same questions, options and correct answer(s).

### Editing scripts

**Edit** on a topic's Script pane, or **edit line N** next to any script problem, opens the script in an editor. Problems are checked as you type and listed beside it; click one to jump to its line. ⌘S saves. Saving goes through `bcn edit`, which:

- refuses to overwrite if the file changed on disk after the editor opened it, e.g. through a OneDrive pull; you can then overwrite deliberately or reload
- keeps the replaced version in the topic's `.history/` folder (the last 30), which is not synced
- validates straight away, so the stage and problems update

Unsaved edits survive leaving the page in the same browser tab.

### Recording script

`bcn script <topic|unit|module>`, or **Recording script** on a topic page, writes the narration alone for the presenter:

- `build/script.en.pdf`: large print, one block per slide with a divider, page numbers.
- `build/script.en.html` and `build/script.en.txt`: the same words for a teleprompter.

It needs only `topic.md`, not a passing validate.

**Teleprompter.** The **Teleprompter** button on a topic page opens the narration full screen in a new tab. It runs in the browser, so nothing needs installing, and it always shows the current script. Space plays and pauses. ↑/↓ change the speed in half steps (5 is about 145 words a minute); below 0 the script runs backwards, and 0 holds still while playing. A small gauge in the bar shows the speed, amber forwards and blue backwards. +/− change the text size. ←/→ or PageUp/PageDown jump between slides, which is what most presentation clickers send. R glides back about three lines, without a jump, to pick up a fluffed line. M mirrors the text for a beam-splitter rig, F goes full screen, and Esc leaves. The text scrolls past a reading line a third of the way down, and settings are remembered in that browser.

**Voice follow.** Press V (or the **Voice** button) and Play listens as well as scrolls: the text moves steadily at a slow base speed (3 by default, changed with ↑/↓), and speech recognition finds the words you have just said and speeds up or slows down to keep that line on the reading line, dimming what you have read. Ad-libs leave it where it is, restarting a sentence takes it back, and skipping a passage takes it forward. A slide jump or a manual scroll tells it where you have moved to. Recognition runs on the computer itself, so no audio leaves it. This needs desktop Chrome or Edge, which download a small English speech model the first time. Other browsers say so rather than fall back to a cloud service. The page must be served over HTTPS or from localhost for the browser to allow the microphone.

**Knob pad.** A cheap three-button, one-knob USB macro pad (USB ID 1189:8890) can drive the teleprompter silently: the knob sets the speed (and runs backwards past 0), and the buttons are voice follow, play/pause and back a bit. The knob press is left unused because its click is loud on a recording. The pad sends F16–F21 so that it does nothing in other apps. See [tooling/prompter-pad/README.md](tooling/prompter-pad/README.md) to program it.

For a separate teleprompter app we suggest [QPrompt](https://qprompt.app/), which is free and open source (GPLv3) with a signed macOS build: open or paste the `.html` file into it. The slide headings show where each slide starts.

### Intro and outro

`bcn bumpers <topic|unit|module> [--lang zh]`, **Intro/outro** on a topic page, or **bumpers** in a module's bulk actions, makes each topic's title card and turns it into two videos:

- `build/bumpers/<id>.card.<lang>.png`: the topic title from that language's front matter, under the logo, at the theme's slide resolution. A long title wraps and shrinks to fit.
- `build/bumpers/<id>.intro.<lang>.mp4` and `<id>.outro.<lang>.mp4`: the cards, with a silent stereo track. The intro starts on its first frame and fades out to black; the outro fades in from black and out again. Both are at the size and frame rate in `[delivery]`.

The look is part of the theme, under `[bumper]` in `theme.toml`: logo file, colours, durations and fade. The logo sits in the theme directory. Until one is set, every run warns `BUMPER_NO_LOGO`.

Once a topic has bumpers, `compose` bakes them into the delivered video in place of the programme-wide `[bumpers]` files, and `package` also delivers them as their own files beside it. Neither the master nor the cue sheet is changed. If the title changes, the bumpers go stale: compose skips them, and package refuses to run until `bcn bumpers` is run again.

### Speaker name tag

`compose` lays a "who is speaking" tag over the first seconds of the presenter's footage, in both full and `--draft` composes: the speaker's name over a role line. The name comes from a `**Speaker.**` line in the course map, so it can be edited on the server like the rest of the map:

```markdown
# KV7016 — Course map

**Speaker.** Dr Jane Smith, Associate Professor, Northumbria University

**Speaker (zh).** 简·史密斯博士，副教授

## Unit 3 — A guest unit

**Speaker.** Prof Alex Guest, Visiting Fellow
```

- **Name and role:** the first comma (or `，`) separates the name from the role line. A line with no comma is a name alone.
- **Module and unit:** above the first unit, the line covers the whole module. Inside a unit, it overrides the module's line for that unit's topics.
- **Mandarin:** `**Speaker (zh).**` is used for Mandarin composes. Without one, the English line is used. A unit's own line, in either language, wins over the module's.
- **Where it sits:** against the right-hand edge of the presenter's half in `side_by_side` (the bottom right of the frame for `inset`), just above the subtitle safe area. It never covers the subtitles or the logo watermark. `align = "left"` under `[name_tag]` moves it to the left.
- **When:** timed from the start of the presenter's footage, after the intro, so neither the cue sheet nor `body_offset` changes. By default it fades in at 1 s and is gone by 6 s.
- **The look:** set under `[name_tag]` in `theme.toml`: timing, colours, accent bar, name size and alignment, in the theme's own fonts.
- **No speaker:** the video is composed without a tag, with an info diagnostic (`COMPOSE_NO_SPEAKER`) saying so.
- **Changing it:** editing the course map or the theme makes the composed video stale, so the next compose rebuilds it.

### Quizzes for the LMS

`bcn qti <unit|module|programme>` exports every unit quiz as a QTI 2.1 package: `<module>/build/qti/<module>-<unit>-quiz.zip`, ready for the LMS's QTI import. A quiz is a unit's `activity.md` with `type: quiz` in its front matter, written the way the content producer writes it:

```markdown
## Question 1

The question, over as many lines or paragraphs as it needs.

- (a) An option → Feedback shown when this option is chosen.
- (b) The right answer ✔ → Correct. Why it is right.
```

- **Options:** ✔ (or ✓) marks a correct option, and → (or `->`) starts its feedback. One correct option makes a single-choice question; several make a "choose all that apply" question, scored all or nothing.
- **In the package:** options stay in the order written, because feedback may refer to them by letter. Each question scores 1 point. Bold and italic come through.
- **Errors block the export:** a question with no correct answer or fewer than two options gets no package, and an older package for that unit is removed. Missing feedback is only a warning.
- **`bcn validate`** reports the same problems, so they show in Diagnostics before anyone exports.

The packages validate against the IMS QTI 2.1 and Content Packaging schemas. Try a first import into the target LMS before relying on it, since each LMS handles feedback slightly differently.

### Overriding a check

Editorial checks (dates, forbidden words, deictic phrases, references to other modules, word counts, slide count, title length) can be overridden two ways. Structural checks (narration blocks, front matter, assets, Mandarin parity) cannot.

- **One finding at a time:** **Acknowledge** on the topic or Diagnostics page, or `bcn ack <topic> --fingerprint FP --note "why"`. The decision is stored in the topic's `review.json` with who, when and why, and the finding becomes info, so validation passes. It is tied to the finding's text, so if the script changes and the text goes, it lapses and anything new is flagged again. **Undo**, or `--clear`, withdraws it.
- **For the whole programme:** set a check's level in `programme.toml`. Warnings never block.

  ```toml
  [validate]
  date_weekdays = false        # default: "Friday" is not treated as a date

  [validate.severity]
  MD_DATE = "warn"             # "error", "warn", "info" or "off"
  ```

### Themes

A theme is `themes/<name>/` (under the programme root, or the bundled [tooling/themes/](tooling/themes/)). It holds a Marp CSS file plus `theme.toml`, which declares:
- the slide resolution
- the subtitle safe area
- a font stack per language
- font files

The default theme bundles Noto Sans SC (SIL OFL), so Mandarin slides and burned-in subtitles never depend on the fonts installed on the build machine. The renderer injects the safe area and fonts into the CSS as variables. The CSS and the overflow checker therefore can't disagree.

Overflow is measured, not guessed. A Node script renders the deck with the same pinned marp-core and Chrome and checks every block element against the content box and the safe area. It names the slide and the element. Overflow is a warning in English and an error in Mandarin.

### Cues

`cues` aligns normalised script tokens to SRT tokens: lowercased, punctuation stripped, contractions expanded, numerals spelled out. Each slide starts at the start of the cue holding the first surviving word after its break.

Confidence per boundary drops for:
- a poorly matched neighbourhood around the break
- words cut at the start of the slide
- a cut spanning the break (heavy penalty)
- a break that falls mid-cue

Divergences are classified as cut, mis-transcription (short and phonetically close), paraphrase, or insertion. Nearby fragments are merged, so a reworded sentence counts as one paraphrase.

The defaults are strict: `min_confidence = 0.8`, `max_divergence = 0.10`. A low-confidence boundary still gets a best-guess `cues.csv`, so the draft can be composed and watched, but the step fails until a person resolves it. Slide-timing errors (`CUE_LOW_CONFIDENCE`, `CUE_CUT_AT_BOUNDARY`, `CUE_SHEET_INVALID`) hold up only compose and package: `subtitles`, and so sending for translation, needs just the script-against-SRT comparison, so it goes ahead. An error in the SRT itself still blocks it. Exceeding `max_divergence` is only a warning, not a failure, since recordings and translations rarely match a script word for word; reviewing a mis-transcription (accept or correct) removes it from the divergence count, since someone has then adjudicated it.

## Starting it for real

```sh
./start.sh           # checks tools, shows what is waiting in OneDrive, starts the UI and opens it
./start.sh --pull    # the same, pulling from OneDrive first
```

The local working copy is `working_area/` in this folder. It is created and filled from the live OneDrive folder on the first run. `BEACON_REMOTE`, `BEACON_ROOT` and `BEACON_PORT` override the defaults.

## Syncing with OneDrive

The pipeline runs on a **local working copy**. The shared OneDrive folder is where content arrives and where other people look, and `bcn sync` moves files between the two on request, never automatically. The UI's **Sync** page does the same thing with buttons.

```sh
# First time: create a local root that points at the shared folder, and pull into it.
bcn sync working_area --pull --init --remote "~/Library/CloudStorage/OneDrive-…/BEACON Content Production - General/Module Development"

bcn sync working_area --pull --dry-run     # what would come in (never downloads)
bcn sync working_area --pull
bcn sync working_area --push               # local script edits, review decisions, finished packages
```

- **Names:** the team's flat names (`KV7016/KV7016-U01-T01.md`) map to the pipeline layout (`KV7016/U01/T01/topic.md`). The nested layout is recognised too. Files that map to nothing, such as the Word module specs, are listed and left alone. The full mapping is at the top of [tooling/bcn/sync.py](tooling/bcn/sync.py).
- **What goes where:** pull brings scripts, Mandarin scripts, course maps, activities, asset requests, assignments, reading lists, assets, review decisions, and the editor's `<id>.mp4` / `<id>.srt` / `<id>.zh.srt`. Push sends the same text files back, never the media, plus finished packages into `<module>/delivery/<id>/`.
- **Conflicts:** `sync-state.json` in the local root records each file as it was at the last sync. A file changed on only one side is copied. A file changed on both sides is a conflict and nothing is overwritten until you choose (`--prefer remote|local --only <path>`, or the buttons on the Sync page).
- **Deletions never sync.** A file on one side only is reported, not removed.
- **Pulled files get the current time** as their modification time, so anything built from an older version shows as stale.
- **Downloads:** only a real pull downloads cloud-only files, and only the ones it needs. A dry run never does.

## NUCS UI

`ui/server/bin/beacon-ui --root PATH [--port 8420]`. A Node backend (TypeScript, Fastify) and a Vue 3 + Quasar front end, in one npm workspace under [ui/](ui/): `shared/` holds the types (bcn's envelopes are generated from `bcn schema` with `npm run gen:envelopes`), `server/` the backend, `app/` the front end. Setup builds it; after that it runs offline.

- **Developing:** run the backend (`./start.sh`, or `npm run dev:server -- --root PATH`), then `npm run dev:app` in `ui/` for the front end with hot reload; it passes `/api` and `/files` through to the backend on port 8420.
- **Checking:** `npm test` runs the backend's tests. The API contract tests in `ui/server/test/contract/` hold the backend to fixed answers for every route, recorded against `example/`. `npm run typecheck` checks both halves.
- **Electron** is not set up yet. The backend is a library (`createServer()` in `ui/server/src/index.ts`) so a desktop build can start it the same way; see the spec, §8 and §9.

**Single user, bound to 127.0.0.1, no authentication.** Requests with a foreign Host or Origin header are refused, and file access is confined to the programme root, symlinks resolved. If more than one person needs it, that is a different, hosted application: decide that deliberately.

- The UI's own SQLite file (job history and preferences only) lives in `~/Library/Application Support/NUCS/`, never in the programme root. Deleting it loses no pipeline state.
- Status comes from `bcn status`. It is polled, refreshed after every job, and refreshed when the tree changes (after 2 s without further change, so half-synced files are not read).
- Jobs run `bcn` as subprocesses: up to two at once, never two on the same topic. Progress is bcn's NDJSON relayed as-is over SSE. Cancel sends SIGINT. Jobs that were running when the backend stopped are marked interrupted.
- To run it permanently, see [scripts/com.beacon.ui.plist](scripts/com.beacon.ui.plist) (launchd).

## Video in object storage

On a server the video does not live on the programme volume. With `S3_MEDIA_BUCKET` set (or `[storage] bucket` in `programme.toml`), master video and the composed, draft and delivered mp4s live in S3 under `<prefix>/<path from the programme root>`, for example `media/KV7015/U01/T01/edit/master.mp4`. In the tree each one is replaced by a small pointer file, `master.mp4.s3.json`, holding its key, size, sha256 and duration. Status, cues and QA read the pointer, so they need no download. Its mtime is the file's freshness stamp, so nothing is rebuilt just because a file moved.

- **Upload and playback** go straight between the browser and S3 (presigned multipart upload, presigned GET). Uploads are staged under `<prefix>/_incoming/` and `bcn media <topic> adopt` checks and moves them into place; replacing an existing master still needs confirmation.
- **Compose** downloads the master to a scratch directory (`BCN_SCRATCH`, default `<topic>/build/`) for that one job, uploads its outputs, and deletes the scratch copy even if the job fails. `package` copies composed videos into `out/` inside S3 without downloading anything.
- **One-time setup:** `deploy/media/setup-bucket.sh` (versioning, CORS for browser uploads, lifecycle for abandoned uploads).
- **Moving existing video over:** `bcn media <programme root> migrate` lists what it would upload; add `--apply` to upload and `--delete` to remove each local file once its upload verifies. `bcn media <programme root> gc --apply` removes abandoned upload and scratch directories that are costing disk.
- With no bucket configured, nothing changes: video stays on local disk.

## Open decisions

These are placeholders in config until someone confirms them:

- **Partner delivery spec:** `[delivery]` in `programme.toml`. This is what `compose` encodes the delivered video to; there is no separate transcode step or toggle any more, since every full compose is already a from-scratch encode to this spec.
- **Composite layout and subtitle safe area:** `[compose]` in `programme.toml`, and `safe_area.bottom` (216 px) in `theme.toml`.
- **Subtitle format:** `[subtitles] format = "srt"`. VTT can be switched on.
- **Cue thresholds:** tune against a real edited topic. Everything here was tested on synthetic media.
- **Word-level timings from the editor:** not used. Cue-level resolution is what the spec asks for.
- **`SF_DATALESS` hydration detection:** implemented but unverified. Check it against a real cloud-only OneDrive file on the target machine, as the spec requires.
- **UI questions (spec §9):** who else needs access, and whether editors get intake without jobs. Both are still undecided; the UI is single-user as built.
