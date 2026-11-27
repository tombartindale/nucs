---
name: "srt-script-align"
description: Correct an auto-generated SRT subtitle file so its text matches the original script, keeping all timestamps. Use whenever the user uploads an .srt (or mentions captions, subtitles, transcript clean-up, ASR errors, Whisper/Teams/Stream/video-editor sidecar SRT) together with a script, markdown lesson file, or narration text and wants the subtitles fixed, aligned, matched to the script, or cleaned up. Also use for KV70xx topic files with "Say:" blockquotes plus a *_mp4.srt. Do not use for translating subtitles or re-timing them.
---

# SRT → script alignment

Fixes speech-to-text mistakes in an SRT by replacing cue text with the script's wording while leaving every cue number and timestamp untouched.

## With NUCS connected (Claude Desktop with the NUCS extension)

If the NUCS tools are available (`align_subtitles_from_disk` among them), **don't run the script below yourself, and don't fetch the topic's script.** NUCS runs this same aligner against the validated script it holds, on the user's own files, so nothing has to be retyped or downloaded:
1. **Align:** call `align_subtitles_from_disk(topic, path)`. `path` is where the user saved the Premiere export: the `.srt` itself, or a folder such as `~/Downloads`, in which case the newest `.srt` there is used, preferring one named for the topic. A file attached to the chat can't be reached this way, so ask where it's saved instead. Say which file it used.
2. **Report:** go through the report it returns, as in "After running — always" below: the cues changed, any script text not spoken (quoted), removed cues and REVIEW flags with timecodes, and likely deliberate deviations. `get_aligned_subtitles(topic)` shows the full corrected SRT if you need to quote cues.
3. **Iterate:** if the user fixes the edit and re-exports, align again.
4. **Install:** when they're happy, call `accept_aligned_subtitles(topic)`. It makes the draft the topic's recorded SRT. If NUCS already holds a different SRT, nothing is replaced. Say so, and only call it again with `replace: true` once the user has agreed. If it says the script has changed since aligning, align again.

Use the steps below only when the NUCS tools aren't there (for example in the claude.ai web app).


## Inputs
1. The script. For topic markdown files, only the `> **Say:** ...` blockquotes are the spoken script (headings, bullets and image lines are slide content, not narration — ignore them). Blockquotes may wrap across several `>` lines; words hyphenated at a line end ("rule-\nbased") are rejoined. For anything else, use `--plain`.
2. The SRT (typically `<topic>_mp4.srt`).

If a file is uploaded but its content isn't in context, read it from `/mnt/user-data/uploads/` first.

## Run
```bash
python /mnt/skills/user/srt-script-align/scripts/align_srt.py SCRIPT.md IN.srt /mnt/user-data/outputs/OUT.srt --report /home/claude/report.json
```
(Use the skill's actual install path if different.) Keep the original SRT filename for the output unless asked otherwise. Options: `--plain`, `--say-prefix`, `--max-line 42`, `--max-drop-run 5`.

## What the script does
- Word-level fuzzy alignment of SRT words to script words; each cue gets the script words that align to it.
- Spelling, punctuation, capitalisation and numbers come from the script (e.g. "organizations"→"organisations", "200km"→"two hundred kilometres").
- Re-wraps to two balanced lines of ≤42 characters; preserves BOM and CRLF.
- Script text with no audio match (run longer than 5 words) is **dropped, not inserted**, because cramming it into a short cue makes unreadable subtitles that don't match the audio.

## Retakes
Recordings often contain false starts or a sentence recorded twice. The script drops cues that match no script wording and prints `REVIEW` lines for orphaned 1–2 word cues beside timing gaps. Where a sentence was recorded twice, word-level alignment can stitch pieces of both takes together; the fix is a cleaned SRT/re-export from the editor, not more aligning. Always list REVIEW lines and removed cues with timecodes in your reply.

## After running — always
1. Verify: cue count, and that joined cue text equals the script minus reported dropped passages.
2. Present the SRT with `present_files`.
3. Tell the user, briefly: how many cues changed; any **script text not spoken** (quote it — it means a re-take or edit is needed); and that wording where the speaker may have deliberately deviated from the script will now disagree with the audio (list a few likely candidates from the report, e.g. tense or singular/plural changes).
4. Do not alter timestamps. If a dropped passage leaves a long gap, mention it rather than retiming.
