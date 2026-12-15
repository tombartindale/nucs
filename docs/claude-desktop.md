# NUCS in Claude Desktop

NUCS can be used from the Claude Desktop app. Claude can then read NUCS, review Mandarin QA items, leave comments, and check and import module content that developers send you. It does this through the **NUCS extension**, which you install yourself. It doesn't need an organisation-wide connector, so no Claude administrator has to approve anything.

```
Claude Desktop ──stdio──▶ NUCS extension (on your computer) ──HTTPS + your token──▶ NUCS /mcp
                                  │
                                  └── import_from_disk: reads allowed folders, uploads to /api/intake/upload
```

- **What the server provides.** `/mcp` on the NUCS server ([ui/server/src/mcp.ts](../ui/server/src/mcp.ts)) offers tools that call NUCS's own API, so every existing rule applies. For example, intake never overwrites a topic that differs unless you ask it to, and only the author of a comment can delete it.
- **Who it acts as.** Everything Claude writes is recorded as you. QA comments show a **via Claude** chip, and intake jobs are labelled `· via Claude` on the Jobs page.
- **What the extension does.** The extension ([ui/desktop-extension/](../ui/desktop-extension/)) passes every server tool through to Claude unchanged, and adds its own tools for reading your files (`import_from_disk`, `align_subtitles_from_disk`, `upload_subtitles_from_disk`), because only something running on your computer can read them. File contents go straight to NUCS and never pass through Claude.

## Setting it up

1. In NUCS, click the **robot icon** in the toolbar to open **Connect Claude Desktop**.
2. Download **nucs.mcpb**, then click **Create token**. Copy the token straight away, because it's only shown once.
3. Double-click `nucs.mcpb`, or in Claude Desktop go to **Settings → Extensions → Install extension**. Fill in:
   - **NUCS address**: as shown in the dialog, for example `https://nucs.example.org`.
   - **API token**: the token you just created. It starts with `nucs_`.
   - **Folders NUCS may import from** (optional): `import_from_disk` can only read inside these folders. If you leave it empty, it uses your Downloads folder.
4. Start a new chat and ask *"What modules are in NUCS?"*

**If extensions are turned off for your Claude account**, the dialog's *If extensions are turned off* section gives you a configuration snippet to paste into Claude Desktop's config file instead. It needs Node.js installed on your computer, and you can't use `import_from_disk` that way, so use the Intake page to import files.

**To disconnect**, revoke the token in the same dialog. Claude loses access straight away. You also lose access automatically if your email address is removed from the sign-in allowlist.

## What you can ask it

| You say | What Claude uses |
|---|---|
| "What's left to do on KV7016?" | `programme_overview`, `get_diagnostics` |
| "Import ~/Downloads/KV7016-U04 from Jane" | the `import_tutor_content` prompt: `import_from_disk` with check_only first, a summary and the diffs, and then the real import only once you agree |
| "Review video:KV7015-U01-T03" | the `review_qa_item` prompt: the English and Mandarin scripts, the Mandarin subtitles, and the existing comments, then a proposed list of anchored comments. It posts only the ones you choose. |
| "Which QA items need attention in KV7015?" | `list_qa_items` |
| "Correct the subtitles for KV7015-U01-T03, the Premiere export is in Downloads" | the `align_subtitles` prompt, or your `srt-script-align` skill. `align_subtitles_from_disk` sends the export to NUCS, which aligns it against the script it holds using the skill's own aligner. Claude goes through the report with you: changes, unspoken script text, retakes and gaps. Re-export and it aligns again. When you're happy, `accept_aligned_subtitles` makes it the recorded SRT. Don't attach the SRT to the chat; just say where it's saved. |
| "Redraw the figures in KV7015-U02-T04 so they can be translated" | the `redraw_diagrams` prompt: `get_slide_image` to look at each PNG figure, a proposed SVG with live text for each diagram you pick, `save_diagram_svg` once you approve it, and finally the word list the translator will get. Photos and real-data charts stay as images. |
| "Show me slide 3 of KV7015-U01-T03 in Mandarin" | `get_rendered_slide` |
| "Reconcile KV7015" | the `reconcile_module` prompt: the course map against the topics that were built (titles, order, minutes, outcome coverage), and assessment alignment. It changes nothing. |

The prompts are listed in Claude Desktop's **+** menu under NUCS.

### Tools

| Tool | Writes? | What it does |
|---|---|---|
| `programme_overview(module?)` | no | Modules, units, stage counts and documents. With a module, also every topic's English and Mandarin state. |
| `get_topic(topic, lang)` | no | The parsed script for each slide (title, narration, word counts), plus the cues and subtitle files |
| `get_topic_source(topic, lang)` | no | The raw `topic.md` or `topic.zh.md` |
| `get_slide_image(topic, path, lang)` | no | An image a slide shows (`assets/…`), as a picture Claude can see; with `zh`, the translator's version when there is one. SVG diagrams come back as their source. |
| `get_rendered_slide(topic, slide, lang)` | no | One slide as NUCS rendered it, once the topic has been rendered |
| `get_diagram_words(topic)` | no | The topic's SVG diagrams with the words the translator gets, one phrase per label with ` | ` where it breaks and figures-only labels (tick values) left out (the exact `<topic>.diagrams.md`), and the images that aren't diagrams |
| `save_diagram_svg(topic, image, svg, replace?)` | yes | Saves an SVG Claude drew in place of a PNG figure: `assets/<name>.svg`, with the slides in `topic.md` and `topic.zh.md` pointed at it. The PNG stays on disk; the old scripts go to `.history/`. Refuses an SVG without live text, and won't overwrite a different SVG unless you agree. Call it again with the SVG's name to revise a diagram. |
| `read_document(path)` | no | The course map, asset requests, reading list, an assignment or an activity (English or Mandarin) |
| `get_subtitles(topic, lang)` | no | The SRT text: the aligned version if one exists, otherwise the editor's |
| `get_diagnostics(path?)` | no | The outstanding diagnostics |
| `list_qa_items(...)`, `get_qa_item(item)` | no | Mandarin QA items, their verdicts and comments |
| `add_qa_comment`, `resolve_qa_comment`, `set_qa_status` | yes | QA actions, recorded as you and marked via Claude |
| `intake_check(text)`, `intake_submit(text, replace?)` | `intake_submit` does | Intake for pasted markdown, the same as the Intake page |
| `import_from_disk(path, check_only, replace, scope?)` | when `check_only` is false | Intake for a folder, `.zip` or `.md` on your computer. Translations in it (`.zh.md`, `.zh.srt`, a topic whose front matter says `lang: zh` or that is written mostly in Chinese) go through the translation import instead, which sets `lang: zh` and checks them against the English; `check_only` checks them the same way and writes nothing. This tool runs in the extension. |
| `get_job_result(job_id)` | no | Waits for a NUCS job to finish and returns its outcome |
| `align_subtitles_from_disk(topic, path?)` | a draft only | Sends the editor's SRT (the file, or the newest `.srt` in a folder, `~/Downloads` by default) to NUCS, which corrects its text against the topic's script and keeps the result as a draft in `<topic>/build/align/`. Returns the report. This tool runs in the extension. |
| `get_aligned_subtitles(topic)` | no | The draft: the corrected SRT and its report, and whether the script has changed since |
| `accept_aligned_subtitles(topic, replace?)` | yes | Makes the draft the topic's recorded SRT. It refuses if the script changed after aligning, and won't replace a different SRT unless you agree. |
| `upload_subtitles_from_disk(topic, path, lang, replace?)` | yes | Uploads an `.srt` from your computer as the topic's recorded SRT, byte for byte. It refuses to replace a different SRT unless you agree. This tool runs in the extension. |

Images embedded in markdown as `data:` URIs are extracted by `bcn intake` into `assets/fig-N.<ext>`, whichever route the content came in by. They're matched to existing images by content, not by position.

## For maintainers

- **Building the extension:** run `npm run build -w desktop-extension` in `ui/`. It writes `ui/desktop-extension/dist/nucs.mcpb`, which the Docker image includes and the server serves at `/api/mcp/extension`. The full `npm run build` builds it too.
- **Adding a tool:** add it in [mcp.ts](../ui/server/src/mcp.ts) only. The extension passes the server's tools through without listing them itself, so it doesn't need a new release. Keep each tool a thin wrapper over an existing API route.
- **Tokens** ([api-tokens.ts](../ui/server/src/api-tokens.ts)):
  - only the sha256 hash is stored;
  - they're accepted only on `/mcp`, `/api/intake/upload`, subtitle uploads to `/api/topic/:id/media`, and `/api/topic/:id/subtitles/align`;
  - they can't create other tokens;
  - the owner is re-checked against the allowlist each time a token is used.
- **How tools call the API:** in-process, with `fastify.inject`. Each call carries a secret generated when the process starts. A request from outside that presents that header with any other value is refused.
- **The aligner** is `tooling/bcn/srtalign.py`, a byte-for-byte copy of the skill's `scripts/align_srt.py`. A test keeps the two identical, so change both together and re-upload the skill.
- **Tests:** `ui/server/test/mcp.test.ts` and `ui/server/test/desktop-extension.test.ts`. The second runs the extension over stdio, as Claude Desktop does. Both need `DATABASE_URL`; see `ui/server/test/harness.ts`.

## Later: module developers using the extension

This is designed but not built. The module developers' interview Projects run in claude.ai, and connecting those to NUCS live would need a claude.ai connector, which only an Owner of the Enterprise organisation can add. Alternatively, each developer could install this same extension in their own Claude Desktop. Local extension tools are available inside Projects in the Desktop app, so the module's interview assistant could then:
- fetch the current templates;
- check a draft against `bcn validate` before the developer approves it;
- confirm a gate was cleared, without taking the developer's word for it;
- submit an approved unit with no copy and paste.

What would need building:

1. **Token roles.** Add `role` (`producer` | `author`) and `modules[]` columns to `api_tokens`. The guard on `/mcp` (in `mcp.ts`) would filter both the tool list and the module argument by role. An author would get read access to their own modules, plus `intake_check` and a new `submit_unit`. They would get no QA writes and no `replace`.
2. **A submissions inbox.** A `submissions` table holding the submitter, the text, the intake dry-run envelope and a status, plus a tab on the Intake page where the producer accepts a submission (which runs the existing intake job) or rejects it with a note. `submit_unit` would only ever write to the inbox, never into the programme root.
3. **Gates.** Gate 1 and gate 2 records for each module, set by the producer, and a `get_gate(module)` tool.
4. **Templates as MCP resources,** served from the canonical templates in the repository, so every module's Project reads the same version.
5. **Instructions that work both ways.** The Project instructions would say: if the NUCS tools are present, check and submit through them; if not, output the unit block as today for the producer to paste. The web and mobile apps have no extensions, so that fallback is always needed.

Costs and risks to weigh before doing this:
- each developer installs the extension and sets up a token once;
- Claude Desktop asks "Allow tool?" the first time each tool is used;
- it only works in the Desktop app;
- your organisation's extension policy, or university-managed machines, may block installation.

Pilot it with one developer on one module before asking others to install anything.
