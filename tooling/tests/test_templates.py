"""The Claude Project templates (authoring/templates/) must pass the checks bcn applies to what
the Projects produce from them, so the format the module leaders' assistant is told to use
and the format NUCS accepts can never drift apart."""

from __future__ import annotations

from pathlib import Path

from bcn.config import DEFAULTS
from bcn.coursemap import validate_doc

TEMPLATES = Path(__file__).resolve().parents[2] / "authoring" / "templates"


def codes(diags):
    return [d.code for d in diags]


def test_the_assignment_brief_template_has_every_required_section():
    path = TEMPLATES / "assignment-brief.md"
    diags = validate_doc(path, "KV7015/assignment-1.md", DEFAULTS["documents"]["assignment_headings"], {"LO1": "", "LO2": ""})
    assert "DOC_HEADING_MISSING" not in codes(diags), [d.message for d in diags]


def test_a_brief_missing_a_section_is_caught_whether_written_as_labels_or_headings(tmp_path):
    required = DEFAULTS["documents"]["assignment_headings"]
    labels = tmp_path / "labels.md"
    labels.write_text("# Assignment 1\n\n**What you are asked to do.** Do it.\n\n**What you submit:** A PDF.\n")
    missing = [d.message for d in validate_doc(labels, "a.md", required, {}) if d.code == "DOC_HEADING_MISSING"]
    assert len(missing) == len(required) - 2
    assert not any("What you submit" in m for m in missing)

    headings = tmp_path / "headings.md"
    headings.write_text("# Assignment 1\n\n" + "".join(f"## {h.split('|')[0]}\n\nText.\n\n" for h in required))
    assert "DOC_HEADING_MISSING" not in codes(validate_doc(headings, "a.md", required, {}))

    # Bold text inside a paragraph is not a section label.
    inline = tmp_path / "inline.md"
    inline.write_text("# Assignment 1\n\nYou will see **What you submit** later.\n")
    assert len([d for d in validate_doc(inline, "a.md", required, {}) if d.code == "DOC_HEADING_MISSING"]) == len(required)


def test_the_course_map_template_parses_with_its_extra_columns(tmp_path):
    from bcn.coursemap import load_course_map

    module = tmp_path / "KV7015"
    module.mkdir()
    (module / "course-map.md").write_text((TEMPLATES / "course-map.md").read_text())
    cm = load_course_map(module)
    assert [d.message for d in cm.diagnostics] == []
    t1, t2 = cm.topics[:2]
    assert (t1.unit, t1.code, t1.title, t1.minutes, t1.outcomes) == ("U01", "T01", "Turning a topic into a question", 10, ["LO1"])
    assert t2.outcomes == ["LO1", "LO2"]
    assert set(cm.outcomes) == {"LO1", "LO2"}
    assert cm.readings["U01"].startswith("Course textbook")


def test_the_topic_template_names_images_the_way_intake_does():
    # authoring/templates/topic.md, the prompt, the image skill and bcn intake's extraction
    # all write assets/fig-<n>.<ext>: unpadded, no leading ./ or /.
    import re

    refs = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", (TEMPLATES / "topic.md").read_text())
    assert refs and all(re.fullmatch(r"assets/fig-[1-9]\d*\.[a-z]+", r) for r in refs), refs


def test_the_assignment_brief_template_passes_the_assignment_checks():
    from bcn.coursemap import validate_assignment

    lines = (TEMPLATES / "assignment-brief.md").read_text(encoding="utf-8").splitlines()
    assert validate_assignment(lines, "KV7015/assignment-1.md", "en") == []


def test_acceptable_ai_use_must_pick_one_option_and_match_its_table():
    from bcn.coursemap import validate_assignment

    def check(body: str, lang: str = "en"):
        return [(d.code, d.level) for d in validate_assignment(("# A\n\n" + body).splitlines(), "a.md", lang)]

    table = "\n\n| Use | Permitted |\n| --- | --- |\n| Ideas | Yes |\n| Code | No |\n\n**Rationale.** Because.\n"
    assert check("**Acceptable AI use.** AI use permitted under the following conditions." + table) == []
    assert check("**Acceptable AI use.** No AI use permitted.\n\n**Rationale.** Because.\n") == []
    assert check("**Acceptable AI use.** AI use permitted under the following conditions.\n\n**Rationale.** x\n") == [("DOC_AI_USE_OPTION", "error")]
    assert check("**Acceptable AI use.** No AI use permitted." + table) == [("DOC_AI_USE_OPTION", "warn")]
    assert check("**Acceptable AI use.** Up to you.\n") == [("DOC_AI_USE_OPTION", "error")]
    assert check("**Acceptable AI use.** No AI use permitted. Any AI use permitted.\n") == [("DOC_AI_USE_OPTION", "error")]
    # The table of uses belongs to the section; the next label ends it.
    assert check("**Acceptable AI use.** No AI use permitted.\n\n**Marking criteria.**" + table) == []
    # Every use is answered Yes or No: not a symbol, not blank. An italic sub-heading row is fine.
    marked = "**Acceptable AI use.** AI use permitted under the following conditions.\n\n| Use | Permitted |\n| --- | --- |\n"
    assert check(marked + "| *Preparing* | |\n| Ideas | Yes |\n| Code | ✘ |\n| Data | |\n") == [("DOC_AI_USE_VALUE", "error")] * 2
    # A translation words the options its own way; only placeholders are checked.
    assert check("**Acceptable AI use.** 不允许。\n", lang="zh") == []


def test_an_unfilled_placeholder_is_caught_but_links_are_not():
    from bcn.coursemap import validate_assignment

    lines = ["**Rationale.** [Explain why.]", "See the [AI principles](https://example.org) and note [^1]."]
    diags = validate_assignment(lines, "a.md", "zh")
    assert [(d.code, d.line) for d in diags] == [("DOC_PLACEHOLDER", 1)]


def test_links_print_as_links_and_unfilled_ones_as_plain_text():
    from bcn.commands.coursemap import _inline

    assert _inline("See [the guide](https://example.org/a?b=1).") == 'See <a href="https://example.org/a?b=1">the guide</a>.'
    assert _inline("Found [here](TODO-URL).") == "Found here."


def test_document_html_joins_wrapped_lines():
    from bcn.commands.coursemap import document_html
    out = document_html("KV7015", """# A proposal

**Asked.** Build
a strategy.

1. **Audit.** Choose
   a decision.
1. **Review.** Judge
the data.

The
[Policy](https://x.example) and [draft](TODO-URL)
sets out how. <script>x</script>

### Declaring AI use""".splitlines(), title="A proposal")
    assert out.count("A proposal</h1>") == 1  # the header's, not the document's own again
    assert "<p><strong>Asked.</strong> Build\na strategy.</p>" in out
    assert "<ol>\n<li><strong>Audit.</strong> Choose\na decision.</li>\n<li><strong>Review.</strong> Judge\nthe data.</li>\n</ol>" in out
    assert '<a href="https://x.example">Policy</a> and draft\nsets out how.' in out
    assert "<script>" not in out and "<h3>Declaring AI use</h3>" in out


def test_brief_title_drops_assignment_number(tmp_path):
    from bcn.commands.docpdf import brief_label, brief_title
    a = tmp_path / "assignment-1.md"
    a.write_text("# Assignment 1 — Data Strategy Portfolio\n", encoding="utf-8")
    assert brief_title(a) == "Data Strategy Portfolio"
    assert brief_label("KV7016", a) == "KV7016 · Assessment brief"
    (tmp_path / "assignment-2.md").write_text("# Second\n", encoding="utf-8")
    (tmp_path / "assignment-2.zh.md").write_text("# 第二\n", encoding="utf-8")
    assert brief_label("KV7016", tmp_path / "assignment-2.zh.md") == "KV7016 · Assessment 2 brief"


def test_a_brief_in_components_passes_the_checks():
    """A finalised brief (KV7016's structure): ## sections, criteria under each component
    after "### How marking works" rather than one Marking criteria table, Yes/No uses."""
    from bcn import cover
    from bcn.config import DEFAULTS
    from bcn.coursemap import validate_assignment, validate_doc

    p = Path(__file__).parent / "fixtures" / "component-brief.md"
    lines = p.read_text(encoding="utf-8").splitlines()
    outcomes = {f"LO{i}": "x" for i in range(1, 6)}
    diags = (validate_doc(p, "KV7016/assignment-1.md", DEFAULTS["documents"]["assignment_headings"], outcomes)
             + validate_assignment(lines, "KV7016/assignment-1.md", "en") + cover.validate(lines, "KV7016/assignment-1.md"))
    assert [d.code for d in diags] == ["DOC_DETAILS_MISSING"]  # only the dates not set yet
    assert cover._addressed(lines) == ["LO1", "LO2", "LO3", "LO4", "LO5"]

    # Without either name, the message offers both.
    bare = [ln for ln in lines if "How marking works" not in ln]
    missing = [d for d in validate_doc(p, "a.md", ["Marking criteria|How marking works"], outcomes, text="\n".join(bare))
               if d.code == "DOC_HEADING_MISSING"]
    assert len(missing) == 1 and "'Marking criteria' section (or 'How marking works')" in missing[0].message
