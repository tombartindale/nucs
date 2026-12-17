"""Every diagnostic code bcn can emit, in one place so it can be enumerated.

Codes are stable. Messages are for humans and may be reworded at any time; the
UI groups, filters and counts by code. Add new codes here and nowhere else.
"""

from __future__ import annotations

# code -> (default level, one-line description)
CODES: dict[str, tuple[str, str]] = {
    # --- usage and environment -------------------------------------------
    "USAGE": ("error", "The command was invoked incorrectly."),
    "ROOT_NOT_FOUND": ("error", "No programme.toml found at or above the path."),
    "PATH_OUTSIDE_ROOT": ("error", "A path resolves outside the programme root."),
    "CONFIG_INVALID": ("error", "programme.toml or module.toml could not be read or has invalid values."),
    "TOOL_MISSING": ("error", "An external binary is not installed where expected."),
    "TOOL_VERSION": ("error", "An external binary is not at the pinned version."),
    "TOOL_FAILED": ("error", "An external binary exited with an error."),
    "CANCELLED": ("error", "The run was cancelled."),
    "INTERNAL": ("error", "An unexpected error inside bcn. This is a bug."),
    # --- filesystem ------------------------------------------------------
    "FS_MISSING": ("error", "A required input file does not exist."),
    "FS_EMPTY": ("error", "A file exists but is zero length."),
    "FS_CORRUPT": ("error", "A file exists but its contents are not what its name claims."),
    "FS_CHECKSUM_MISMATCH": ("error", "A packaged file does not match manifest.json."),
    "FS_NOT_HYDRATED": ("error", "A file is a cloud-only placeholder and its contents are not on disk."),
    "FS_SYNC_CONFLICT": ("error", "A sync conflict copy sits beside the real file."),
    "FS_WRONG_CASE": ("error", "A file or directory name differs from the expected name only by case."),
    "FS_UNEXPECTED_FILE": ("info", "A file the tooling does not expect is present; it is ignored."),
    "FS_UNSTABLE": ("warn", "A file was modified in the last few seconds and may still be syncing."),
    "STEP_PREREQUISITE": ("error", "A previous step has not been run, or its output is stale."),
    # --- markdown and content --------------------------------------------
    "MD_FRONT_MATTER_MISSING": ("error", "topic.md does not begin with a front matter block."),
    "MD_FRONT_MATTER_KEYS": ("error", "Front matter keys are not exactly topic_id, title, minutes, lang."),
    "MD_FRONT_MATTER_VALUE": ("error", "A front matter value is malformed."),
    "MD_TOPIC_ID_FORMAT": ("error", "topic_id does not match the required pattern."),
    "MD_TOPIC_ID_PATH": ("error", "topic_id does not match the directory the file lives in."),
    "MD_NO_SLIDES": ("error", "No slide content found."),
    "MD_SAY_MISSING": ("error", "A slide has no > **Say:** narration block."),
    "MD_SAY_MULTIPLE": ("error", "A slide has more than one > **Say:** block."),
    "MD_SAY_NOT_LAST": ("error", "A > **Say:** block is not the last element on its slide."),
    "MD_SAY_IN_ZH": ("error", "A Mandarin source file contains a > **Say:** block."),
    "MD_SLIDE_COUNT": ("error", "Slide count is outside the allowed range."),
    "MD_WORD_COUNT": ("error", "Total narration length is outside tolerance for the declared minutes."),
    "MD_SLIDE_WORDS": ("error", "One slide's narration is too short or too long."),
    "MD_TITLE_LENGTH": ("error", "A slide title is too long."),
    "MD_SLIDE_TITLE_MISSING": ("warn", "A slide has no heading."),
    "MD_DATE": ("error", "Narration or slide text contains a date."),
    "MD_FORBIDDEN": ("error", "Text contains a forbidden string."),
    "MD_LOCALIZATION": ("error", "Text names a country, institution or agency, tying it to one place."),
    "MD_PERSON_NAME": ("error", "Text appears to name a person, which may not carry over to reuse."),
    "MD_MODULE_REFERENCE": ("error", "Text refers to another module, or assumes an order modules are taken in."),
    "MD_DEICTIC": ("error", "Narration refers to something on screen."),
    "MD_IMAGE_ALT": ("error", "An image has empty alt text."),
    "MD_IMAGE_PATH": ("error", "An image path is not a relative path into assets/."),
    "MD_ASSET_MISSING": ("error", "A referenced asset file does not exist."),
    "MD_ZH_CHARS": ("error", "A Mandarin slide carries more characters than the sanity limit."),
    "MD_ZH_UNTRANSLATED": ("error", "A Mandarin title or slide heading has no Chinese in it; it was probably left in English."),
    "MD_PARITY_COUNT": ("error", "Mandarin slide count differs from the English."),
    "MD_PARITY_BREAK": ("error", "A Mandarin slide break sits in a different position from the English."),
    "MD_EN_INVALID": ("error", "The English source must validate before the Mandarin can be checked against it."),
    # --- module documents ------------------------------------------------
    "DOC_MISSING": ("error", "A module document is missing."),
    "DOC_HEADING_MISSING": ("error", "A required heading is missing from a module document."),
    "DOC_DETAILS_LABEL": ("warn", "An assignment brief's front matter has a key that is not on its cover."),
    "DOC_DETAILS_MISSING": ("warn", "An assignment brief's front matter is missing some of its cover's details."),
    "DOC_PLACEHOLDER": ("error", "An assignment brief still has a [bracketed] template placeholder."),
    "DOC_AI_USE_OPTION": ("error", "An assignment brief's Acceptable AI use section does not pick exactly one option, or its table does not match it."),
    "DOC_AI_USE_VALUE": ("error", "A use in an assignment brief's table of permitted AI uses is not answered Yes or No."),
    "DOC_ID_FORMAT": ("error", "A unit, topic or outcome id is malformed."),
    "DOC_OUTCOME_UNKNOWN": ("error", "A document references a learning outcome not in the course map."),
    "DOC_DUPLICATE_ID": ("error", "An id appears more than once."),
    "DOC_MODULE_REFERENCE": ("error", "A module document refers to another module, or assumes an order modules are taken in."),
    "DOC_TOPIC_NOT_IN_MAP": ("error", "A topic is not listed in the course map."),
    "READINGLIST_EMPTY": ("info", "No unit in the course map has a Reading paragraph."),
    "OVERVIEW_EMPTY": ("info", "The course map has no unit sections to summarise in the module overview."),
    "OVERVIEW_EXISTS": ("info", "The module overview (extra-module-overview.md) already exists and was not replaced; --force replaces it."),
    "DOCPDF_NOTHING": ("info", "No assignment, activity or published reading list was found in scope."),
    "DOCPDF_COVER_INCOMPLETE": ("warn", "An assignment brief's cover has empty cells, printed as Not set: its front matter is missing them."),
    "DOCPDF_POLICY_UNTRANSLATED": ("warn", "A Mandarin assignment brief ends with the English policy text, because assignment-policy.zh.md does not exist."),
    "DOCPDF_POLICY_ZH_OUTDATED": ("warn", "assignment-policy.zh.md is older than the English policy text it translates."),
    # --- render ----------------------------------------------------------
    "RENDER_DIAGRAM_TEXT_WIDE": ("warn", "A translated diagram label came out much wider than the English, so it may not fit its box."),
    "RENDER_FAILED": ("error", "Marp did not produce the expected output."),
    "RENDER_SLIDE_COUNT": ("error", "Rendered slide count differs from the parsed slide count."),
    "RENDER_OVERFLOW": ("warn", "Content overflows the slide's content box. Blocking for Mandarin."),
    "RENDER_SAFE_AREA": ("warn", "Content sits inside the subtitle safe area. Blocking for Mandarin."),
    "RENDER_THEME": ("error", "The theme is missing or its theme.toml is invalid."),
    "RENDER_RESOLUTION": ("error", "A rendered PNG is not at the theme's declared resolution."),
    # --- cues ------------------------------------------------------------
    "CUE_LOW_CONFIDENCE": ("error", "A slide boundary could not be located with enough confidence."),
    "CUE_MID_CUE": ("warn", "A slide boundary falls part way through a subtitle cue."),
    "CUE_SRT_ORDER": ("error", "SRT cue timecodes are not strictly ascending."),
    "CUE_SRT_PAST_END": ("error", "The final SRT cue ends after the video does."),
    "CUE_SRT_SHORT": ("warn", "The final SRT cue ends well before the video does."),
    "CUE_PAIR_MISMATCH": ("warn", "The SRT and the video do not look like a matching pair."),
    "CUE_HEAVY_DIVERGENCE": ("warn", "Too much of the script is absent from or differs from the SRT."),
    "CUE_CUT": ("info", "A span of script is absent from the SRT."),
    "CUE_CUT_AT_BOUNDARY": ("error", "A cut spans a slide boundary; a human must place it."),
    "CUE_MISTRANSCRIPTION": ("warn", "The SRT probably mishears the script here."),
    "CUE_PARAPHRASE": ("warn", "The presenter departed from the approved script."),
    "CUE_INSERTION": ("info", "The SRT contains words that are not in the script."),
    "CUE_SHEET_INVALID": ("error", "cues.csv is malformed or disagrees with the slide count."),
    "SRT_PARSE": ("error", "The SRT could not be parsed."),
    "SRT_ZH_UNTRANSLATED": ("warn", "A Mandarin SRT cue has the same text as the English."),
    "SRT_LINE_LENGTH": ("info", "A subtitle line was rewrapped to the configured maximum."),
    "SRT_CUE_DURATION": ("warn", "A subtitle cue is longer than the configured maximum; timings are never changed."),
    "SRT_CORRECTION": ("info", "A reviewed mis-transcription correction was applied to the subtitle text."),
    # --- bumpers ---------------------------------------------------------
    "BUMPER_NO_TITLE": ("error", "The topic's front matter has no title to put on the title card."),
    "BUMPER_NO_LOGO": ("warn", "The theme names no logo, so the outro card is blank."),
    "BUMPER_TITLE_FIT": ("warn", "The title does not fit the title card even at the smallest size."),
    # --- quizzes (qti, and validate on a quiz activity.md) -------------
    "QUIZ_NO_QUESTIONS": ("error", "A quiz has no ## question sections."),
    "QUIZ_FORMAT": ("error", "A quiz question is malformed: no text, too few options, or a repeated option letter."),
    "QUIZ_NO_CORRECT": ("error", "A quiz question has no option marked correct with ✔."),
    "QUIZ_NO_FEEDBACK": ("warn", "A quiz option has no → feedback."),
    "QUIZ_NOT_A_QUIZ": ("info", "The activity is not a quiz, so there is nothing to export."),
    "QUIZ_ZH_PARITY": ("error", "A translated quiz has a different question count, options, or correct answer(s) than the English."),
    # --- compose ---------------------------------------------------------
    "COMPOSE_BUMPER": ("warn", "A bumper is missing or out of date; the draft goes ahead without it."),
    "COMPOSE_NAME_TAG": ("warn", "The speaker's name tag could not be rendered; the video was composed without it."),
    "COMPOSE_NO_SPEAKER": ("info", "The course map names no speaker for the topic, so the video has no name tag."),
    # --- package ---------------------------------------------------------
    "PKG_COUNT_MISMATCH": ("error", "Slide image count, cue sheet rows and source slide count disagree."),
    "PKG_TRANSCODED": ("info", "The video was transcoded to the delivery specification."),
    "PACKAGE_STALE_LAYOUT": ("warn", "An extra layout's composed video is older than its sources; it was not delivered this run."),
    # --- review ----------------------------------------------------------
    "REVIEW_UNKNOWN_ITEM": ("error", "No suspected mis-transcription with that id."),
    # --- edit ------------------------------------------------------------
    "EDIT_CONFLICT": ("error", "The file changed on disk while it was being edited; the edit was not saved."),
    "EDIT_SAVED": ("info", "Edited text was saved."),
    "EDIT_DELETED": ("info", "An assignment brief was deleted; its text is kept in .history/."),
    # --- caption -----------------------------------------------------------
    "CAPTION_SAVED": ("info", "A subtitle cue's text was corrected."),
    "CAPTION_RANGE": ("error", "The requested cue index does not exist in this subtitle file."),
    # --- intake ----------------------------------------------------------
    "INTAKE_NO_TOPICS": ("error", "No topic front matter was found in the pasted text."),
    "INTAKE_NOT_IN_MAP": ("error", "The pasted topic is not in the course map."),
    "INTAKE_EXISTS_DIFFERS": ("error", "The topic file already exists with different content."),
    "INTAKE_UNCHANGED": ("info", "The topic file already exists with identical content."),
    "INTAKE_WRITTEN": ("info", "The topic file was written."),
    "INTAKE_REPLACED": ("warn", "The topic file already existed and differed; it was overwritten because --replace was set."),
    "INTAKE_ASSET_WRITTEN": ("info", "An asset file from the source was written alongside the topic."),
    "INTAKE_ASSET_AMBIGUOUS": ("warn", "An asset's filename matched more than one differing file in the source; the first was used."),
    "INTAKE_IMAGE_CORRUPT": ("error", "An image embedded in the markdown is damaged or cut off, so the topic was not written."),
    "INTAKE_TRANSLATED": ("error", "A translated topic cannot be taken as English: intake refused it, so the English topic.md is untouched."),
    "INTAKE_IMAGE_EXTRACTED": ("info", "An image embedded in the markdown as a data: URI was extracted into the topic's assets/ (or matched one already there by content)."),
    # --- project (Claude Project packs, new modules) ----------------------
    "MODULE_CODE_INVALID": ("error", "A new module's code is not two capital letters and four digits."),
    "MODULE_EXISTS": ("error", "A module with that code already exists, so it was not created."),
    "PROJECT_SOURCE_MISSING": ("error", "The Claude Project instructions and templates (authoring/) are not installed."),
    # --- subalign (correcting an editor's SRT against the script) ---------
    "SUBALIGN_NO_SCRIPT": ("error", "The topic's script has no narration to align subtitles to."),
    "SUBALIGN_SRT_INVALID": ("error", "The SRT to align could not be read."),
    # --- diagram ---------------------------------------------------------
    "DIAGRAM_SAVED": ("info", "A slide image was replaced by an SVG diagram, and the slides now show it."),
    "DIAGRAM_INVALID": ("error", "The file given as a diagram is not an SVG bcn can read."),
    "DIAGRAM_NO_TEXT": ("error", "The SVG has no live text, so it could not be translated by its words."),
    "DIAGRAM_EXISTS": ("error", "A different SVG of that name already exists; nothing was written."),
    "DIAGRAM_NOT_ON_SLIDE": ("error", "The image to replace is not shown on any slide of the topic."),
    "DIAGRAM_LAYOUT": ("warn", "The SVG breaks a drawing rule for diagrams (viewBox, size, embedded images)."),
    "DIAGRAM_TRANSLATION_PENDING": ("warn", "A translated version of the replaced image is no longer shown; the diagram's words need translating."),
    # --- translation -----------------------------------------------------
    "XL_NOT_READY": ("error", "A topic is not ready to export for translation."),
    "XL_EXPORTED": ("info", "A topic was exported for translation."),
    "XL_NO_HANDOUT": ("warn", "A topic was exported without its slides-and-narration handout: its slides are not rendered for the current script."),
    "XL_HANDOUT_OUTDATED": ("warn", "A topic was exported with a slides-and-narration handout older than its script, named as outdated."),
    "XL_IMPORTED": ("info", "A translated file was placed."),
    "XL_IMAGES_MISSING": ("warn", "Some slide images have no Mandarin version yet, so the Mandarin slides still show the English; they are not finished until every image is in."),
    "XL_WOULD_IMPORT": ("info", "A translated file would be placed; this was a dry run, so nothing was written."),
    "XL_DIAGRAM_NO_TEXT": ("info", "A slide diagram has no live text, so it was sent as an image for the translator to edit."),
    "XL_DIAGRAM_PARITY": ("error", "A returned diagram text section does not have the English's numbered lines, in order, all translated."),
    "XL_DIAGRAM_CHANGED": ("error", "A diagram changed after its words were sent for translation; they may no longer line up."),
    "XL_EXTRA_HEADINGS": ("error", "A translated additional document's headings do not match the English: one is missing, added, or at another level."),
    "XL_UNKNOWN_FILE": ("warn", "A returned file does not name a known topic."),
    # --- transfer ----------------------------------------------------------
    "XFER_NOTHING_TO_EXPORT": ("error", "Nothing in scope matched a file bcn transfer recognises."),
    "XFER_UNRECOGNIZED": ("warn", "An imported file does not match a known name; it was not placed."),
    "XFER_OUT_OF_SCOPE": ("error", "An imported file names a module outside the import's scope."),
    "XFER_EXISTS_DIFFERS": ("error", "An imported file already exists with different content."),
    "XFER_UNCHANGED": ("info", "An imported file already exists with identical content."),
    "XFER_WRITTEN": ("info", "An imported file was written."),
    "BUNDLE_SNAPSHOT": ("error", "A remote job's inputs cannot be snapshotted, or a runner workspace has no snapshot."),
    "BUNDLE_REJECTED": ("error", "A runner's output archive holds a file the command may not write; nothing was applied."),
    # --- sync --------------------------------------------------------------
    "SYNC_NOT_CONFIGURED": ("error", "No [sync] remote is set in programme.toml."),
    "SYNC_REMOTE_MISSING": ("error", "The shared folder is not where programme.toml says it is."),
    "SYNC_CONFLICT": ("error", "A file changed on both sides since the last sync; neither was overwritten."),
    "SYNC_COPIED": ("info", "A file was copied."),
    "SYNC_ONE_SIDE": ("info", "A file exists on one side only and was left alone; deletions never sync."),
    "SYNC_REMOTE_CONFLICT_COPY": ("error", "The shared folder holds a sync conflict copy of a file."),
    "SYNC_UNSTABLE": ("warn", "A file changed in the last few seconds and was skipped this time."),
    "SYNC_DOWNLOAD_FAILED": ("error", "A cloud-only file could not be downloaded."),
    # --- qa --------------------------------------------------------------
    "QA_TOPIC_NO_DIR": ("error", "A topic in the course map has no directory."),
    "QA_DIR_NOT_IN_MAP": ("error", "A topic directory is not in the course map."),
    "QA_ACTIVITY_MISSING": ("error", "A unit has no activity.md."),
    "QA_OUTCOME_UNCOVERED": ("error", "A learning outcome is not covered by any topic."),
    "QA_ASSET_OUTSTANDING": ("error", "A topic references an outstanding asset request."),
    "QA_UNIT_DURATION": ("error", "A unit's total video duration is outside the allowed range."),
    "QA_ARTEFACT_MISSING": ("error", "A topic with a video lacks slides, subtitles or a cue sheet."),
    "QA_ARTEFACT_STALE": ("error", "An artefact is older than the source markdown."),
    "QA_VIDEO_DURATION": ("error", "Video duration is outside tolerance for the declared minutes."),
    "QA_UNREVIEWED_MISTRANSCRIPTION": ("error", "A suspected mis-transcription has not been reviewed."),
    "QA_ZH_OVERFLOW": ("error", "The Mandarin render reports overflow."),
}

LEVELS = ("error", "warn", "info")


def level_of(code: str) -> str:
    return CODES[code][0]


def describe(code: str) -> str:
    return CODES[code][1]


# Errors about where slides change. Only compose and package use slide timings, so these
# fail cues without holding up the subtitle side (subtitles, then sending for translation),
# which needs only the script-against-SRT comparison. An error about the SRT itself still does.
SHEET_CODES = frozenset({"CUE_LOW_CONFIDENCE", "CUE_CUT_AT_BOUNDARY", "CUE_SHEET_INVALID"})
