"""bcn qti: quiz markdown to a QTI 2.1 package."""

import io
import zipfile
import xml.etree.ElementTree as ET

from bcn.quiz import parity_diagnostics, parse_quiz, qti_package

from .conftest import age
from .test_cli import bcn

NS = {"q": "http://www.imsglobal.org/xsd/imsqti_v2p1", "cp": "http://www.imsglobal.org/xsd/imscp_v1p1"}

QUIZ = """---
unit: KV7015-U01
type: quiz
lang: en
---

# Unit 1 — Check your understanding

Answer every question.

## Question 1

A model scores 94% on test data. What does the score
tell the firm about a **new** depot?

- (a) It will be 94% accurate there → The score only describes data like the test data.
- (b) Very little ✔ → Correct. A test score is a statement about situations like the test data.

## Question 2

Which are signs of drift? Choose all that apply.

- (a) Predictions get worse over time ✔ → Correct.
- (b) The inputs start to look different ✓ -> Correct. Changing inputs are drift
  even before accuracy falls.
- (c) The model file changes → The model not changing is the point.
"""


def _write(tree, text=QUIZ):
    p = tree / "KV7015" / "U01" / "activity.md"
    p.write_text(text)
    return p


def _package(tree):
    return tree / "KV7015" / "build" / "qti" / "KV7015-U01-quiz.zip"


def test_parse_quiz(tree):
    q = parse_quiz(_write(tree), "activity.md")
    assert q.title == "Unit 1 — Check your understanding" and q.front["type"] == "quiz"
    assert [x.title for x in q.questions] == ["Question 1", "Question 2"]
    one, two = q.questions
    assert one.stem == ["A model scores 94% on test data. What does the score tell the firm about a **new** depot?"]
    assert [(o.letter, o.correct) for o in one.options] == [("a", False), ("b", True)]
    assert one.options[1].text == "Very little" and one.options[1].feedback.startswith("Correct. A test score")
    assert two.multiple and [o.correct for o in two.options] == [True, True, False]
    assert two.options[1].feedback == "Correct. Changing inputs are drift even before accuracy falls."
    assert q.diagnostics == []


def test_lazy_continuation_and_stray_text(tree):
    text = QUIZ.replace("- (c) The model file changes → The model not changing is the point.\n",
                        "- (c) The model file changes → The model not\nchanging is the point.\n\nA stray note.\n")
    q = parse_quiz(_write(tree, text), "activity.md")
    assert q.questions[1].options[2].feedback == "The model not changing is the point."
    assert [d.code for d in q.diagnostics] == ["QUIZ_FORMAT"] and "after the options" in q.diagnostics[0].message


def test_package_structure(tree):
    data = qti_package(parse_quiz(_write(tree), "activity.md"), "KV7015-U01-quiz")
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    assert names == {"imsmanifest.xml", "KV7015-U01-quiz.xml",
                     "items/KV7015-U01-quiz-q01.xml", "items/KV7015-U01-quiz-q02.xml"}
    man = ET.fromstring(z.read("imsmanifest.xml"))
    types = [r.get("type") for r in man.iterfind(".//cp:resource", NS)]
    assert types == ["imsqti_test_xmlv2p1", "imsqti_item_xmlv2p1", "imsqti_item_xmlv2p1"]
    test = ET.fromstring(z.read("KV7015-U01-quiz.xml"))
    assert [r.get("href") for r in test.iterfind(".//q:assessmentItemRef", NS)] == \
        ["items/KV7015-U01-quiz-q01.xml", "items/KV7015-U01-quiz-q02.xml"]

    one = ET.fromstring(z.read("items/KV7015-U01-quiz-q01.xml"))
    assert one.find("q:responseDeclaration", NS).get("cardinality") == "single"
    assert [v.text for v in one.iterfind(".//q:correctResponse/q:value", NS)] == ["B"]
    assert one.find(".//q:choiceInteraction", NS).get("shuffle") == "false"
    assert one.find(".//q:itemBody/q:p/q:strong", NS).text == "new"
    assert [f.get("identifier") for f in one.iterfind("q:modalFeedback", NS)] == ["A", "B"]

    two = ET.fromstring(z.read("items/KV7015-U01-quiz-q02.xml"))
    assert two.find("q:responseDeclaration", NS).get("cardinality") == "multiple"
    assert two.find(".//q:choiceInteraction", NS).get("maxChoices") == "0"
    assert [v.text for v in two.iterfind(".//q:correctResponse/q:value", NS)] == ["A", "B"]
    assert data == qti_package(parse_quiz(_write(tree), "activity.md"), "KV7015-U01-quiz"), "byte-identical on rebuild"


def test_command_writes_skips_and_refuses(tree, capsys):
    src = _write(tree)
    code, env = bcn(capsys, "qti", str(tree / "KV7015"))
    assert code == 0 and env["ok"], env["diagnostics"]
    r = env["results"][0]
    assert r["questions"] == 2 and r["multiple_response"] == 1 and r["package"] == "KV7015/build/qti/KV7015-U01-quiz.zip"
    assert _package(tree).is_file() and env["artifacts"][0]["kind"] == "qti"

    code, env = bcn(capsys, "qti", str(src))  # the file itself is a valid target
    assert env["results"][0]["skipped"] is True

    # A question with no correct answer: no package, and the old one goes.
    age(_package(tree), 60)
    _write(tree, QUIZ.replace(" ✔ →", " →"))
    code, env = bcn(capsys, "qti", str(tree / "KV7015/U01"))
    assert code == 1 and "QUIZ_NO_CORRECT" in [d["code"] for d in env["diagnostics"]]
    assert env["results"][0]["package"] is None and not _package(tree).exists()


def test_not_a_quiz(tree, capsys):
    code, env = bcn(capsys, "qti", str(tree / "KV7015/U01"))  # the fixture's activity is a task
    assert code == 0 and [d["code"] for d in env["diagnostics"]] == ["QUIZ_NOT_A_QUIZ"]


def test_validate_reports_quiz_problems(tree, capsys):
    _write(tree, QUIZ.replace(" ✔ →", " →"))
    code, env = bcn(capsys, "validate", str(tree / "KV7015"))
    assert "QUIZ_NO_CORRECT" in [d["code"] for d in env["diagnostics"]]


# -- translation parity -------------------------------------------------------------------

ZH_QUIZ = """---
unit: KV7015-U01
type: quiz
lang: zh
---

# 第一单元 — 检查你的理解

回答每个问题。

## 问题一

一个模型在测试数据上得分94%。这个分数能告诉公司关于一个**新**仓库的什么信息？

- (a) 它在那里的准确率将是94% → 该分数只描述了像测试数据一样的数据。
- (b) 很少 ✔ → 正确。测试分数是关于类似测试数据情况的陈述。

## 问题二

哪些是漂移的迹象？选择所有适用的。

- (a) 预测随时间变差 ✔ → 正确。
- (b) 输入开始看起来不同 ✓ -> 正确。即使准确率还没有下降，输入的变化就是漂移。
- (c) 模型文件发生变化 → 模型不变化才是关键。
"""


def test_parity_matching_quizzes_pass(tree):
    en = parse_quiz(_write(tree), "activity.md")
    zh = parse_quiz(_write(tree, ZH_QUIZ), "activity.zh.md")
    assert parity_diagnostics(en, zh, "activity.zh.md") == []


def test_parity_flags_question_count_mismatch(tree):
    en = parse_quiz(_write(tree), "activity.md")
    short_zh = ZH_QUIZ.split("## 问题二")[0]
    zh = parse_quiz(_write(tree, short_zh), "activity.zh.md")
    diags = parity_diagnostics(en, zh, "activity.zh.md")
    assert len(diags) == 1 and diags[0].code == "QUIZ_ZH_PARITY" and "1 question" in diags[0].message


def test_parity_flags_relettered_option(tree):
    en = parse_quiz(_write(tree), "activity.md")
    relettered = ZH_QUIZ.replace("- (a) 它在那里的准确率将是94%", "- (c) 它在那里的准确率将是94%")
    zh = parse_quiz(_write(tree, relettered), "activity.zh.md")
    diags = parity_diagnostics(en, zh, "activity.zh.md")
    assert len(diags) == 1 and diags[0].code == "QUIZ_ZH_PARITY" and "options" in diags[0].message


def test_parity_flags_flipped_correct_answer(tree):
    en = parse_quiz(_write(tree), "activity.md")
    flipped = ZH_QUIZ.replace("(a) 它在那里的准确率将是94% →", "(a) 它在那里的准确率将是94% ✔ →").replace("(b) 很少 ✔ →", "(b) 很少 →")
    zh = parse_quiz(_write(tree, flipped), "activity.zh.md")
    diags = parity_diagnostics(en, zh, "activity.zh.md")
    assert len(diags) == 1 and diags[0].code == "QUIZ_ZH_PARITY" and "correct" in diags[0].message


# -- PDF rendering (bcn docpdf) -----------------------------------------------------------

def test_quiz_html_marks_correct_option_and_shows_feedback(tree):
    from bcn.commands.coursemap import quiz_html

    quiz = parse_quiz(_write(tree), "activity.md")
    html = quiz_html(quiz, "KV7015", quiz.title, theme=None)
    assert "<h2>Question 1</h2>" in html and "<h2>Question 2</h2>" in html
    assert "Very little ✔" in html
    assert "<div class='feedback'>Correct. A test score is a statement about situations like the test data.</div>" in html
    assert "class='correct'" in html


def test_policy_for_picks_language_and_warns(tmp_path):
    from bcn.commands.docpdf import POLICY_EN, POLICY_ZH, policy_for

    assert policy_for(tmp_path, "en") == (None, None)
    (tmp_path / POLICY_EN).write_text("## Policies\n\nLate work loses marks.\n", encoding="utf-8")
    assert policy_for(tmp_path, "en") == (tmp_path / POLICY_EN, None)

    path, warn = policy_for(tmp_path, "zh")
    assert path == tmp_path / POLICY_EN and warn.code == "DOCPDF_POLICY_UNTRANSLATED"

    (tmp_path / POLICY_ZH).write_text("## 政策\n", encoding="utf-8")
    assert policy_for(tmp_path, "zh") == (tmp_path / POLICY_ZH, None)

    age(tmp_path / POLICY_ZH, 60)
    path, warn = policy_for(tmp_path, "zh")
    assert path == tmp_path / POLICY_ZH and warn.code == "DOCPDF_POLICY_ZH_OUTDATED"


def test_policy_body_drops_front_matter():
    from bcn.commands.docpdf import _body

    assert _body(["---", "lang: en", "---", "## Policies"]) == ["## Policies"]
    assert _body(["## Policies"]) == ["## Policies"]


def test_docpdf_closes_briefs_with_policy_and_reprints_on_change(tree, capsys, monkeypatch):
    from bcn.commands import docpdf
    from bcn.commands.status import _doc_pdf

    printed: dict[str, str] = {}

    def fake_print(page_html, out, work_dir, tl, label):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF")
        printed[out.name] = page_html

    monkeypatch.setattr(docpdf.tools, "require", lambda cfg, *names: None)
    monkeypatch.setattr(docpdf, "_print", fake_print)
    mod = tree / "KV7015"
    (mod / "assignment-1.md").write_text("# Assignment 1\n\nDo the thing.\n", encoding="utf-8")
    (mod / "assignment-1.zh.md").write_text("# 作业 1\n\n做这件事。\n", encoding="utf-8")
    (tree / docpdf.POLICY_EN).write_text("---\nlang: en\n---\n## Late work\n\nLate work loses marks.\n", encoding="utf-8")

    code, env = bcn(capsys, "docpdf", str(mod))
    assert "Late work loses marks." in printed["assignment-1.pdf"] and "lang: en" not in printed["assignment-1.pdf"]
    assert "Late work loses marks." in printed["assignment-1-zh.pdf"]  # falls back to the English
    assert "Late work" not in printed["U01-activity.pdf"]
    codes = [d["code"] for d in env["diagnostics"]]
    assert codes.count("DOCPDF_POLICY_UNTRANSLATED") == 1

    for f in (mod / "build").glob("*.pdf"):
        age(f, -60)  # PDFs newer than every source: fresh
    assert _doc_pdf(tree, "KV7015", "assignment-1.md")["stale"] is False
    (tree / docpdf.POLICY_ZH).write_text("## 迟交\n\n迟交扣分。\n", encoding="utf-8")
    age(tree / docpdf.POLICY_ZH, -120)
    assert _doc_pdf(tree, "KV7015", "assignment-1.md")["stale"] is True

    printed.clear()
    code, env = bcn(capsys, "docpdf", str(mod))
    assert "迟交扣分。" in printed["assignment-1-zh.pdf"] and "U01-activity.pdf" not in printed



def test_cover_fields_come_from_front_matter_and_unknown_keys_warn():
    from bcn import cover

    lines = ["---", "module: KV7015", "year: 2026-27 / Semester 1", "deadline: '16:00 GMT on 4 December 2026'", "tutour: x", "---", "# A"]
    diags = cover.validate(lines, "a.md")
    assert [(d.code, d.level) for d in diags] == [("DOC_DETAILS_LABEL", "warn"), ("DOC_DETAILS_MISSING", "warn")]
    assert "year" not in diags[1].message and "tutor" in diags[1].message
    assert cover.front_matter(lines)["deadline"][0] == "16:00 GMT on 4 December 2026"


def test_brief_pdf_opens_with_cover_and_outcomes(tree, capsys, monkeypatch):
    from bcn.commands import docpdf
    from bcn.commands.status import _doc_pdf

    printed: dict[str, str] = {}

    def fake_print(page_html, out, work_dir, tl, label):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF")
        printed[out.name] = page_html

    monkeypatch.setattr(docpdf.tools, "require", lambda cfg, *names: None)
    monkeypatch.setattr(docpdf, "_print", fake_print)
    mod = tree / "KV7015"
    (mod / "assignment-1.md").write_text("---\nmodule: KV7015\n---\n\n# Assignment 1 — A proposal\n\n**What you are asked to do.** Propose.\n\n"
                                         "**Outcomes addressed.** LO2.\n", encoding="utf-8")
    code, env = bcn(capsys, "docpdf", str(mod))
    page = printed["assignment-1.pdf"]
    assert "module: KV7015" not in page  # front matter never prints
    assert page.index("A proposal</h1>") < page.index("Module Code:") < page.index("What you are asked to do")
    assert "<td>Test module</td>" in page and "<td>A proposal</td>" in page and "<em>Not set</em>" in page
    # One assessment: no "Assignment 1" anywhere, and the title prints once, in the header.
    assert "Assignment 1" not in page and page.count("A proposal</h1>") == 1
    assert "KV7015 · Assessment brief" in page
    assert "<strong>LO2</strong> Do the second thing." in page and "Do the first thing" not in page
    assert "DOCPDF_COVER_INCOMPLETE" in [d["code"] for d in env["diagnostics"]]

    # The Mandarin brief's cover comes from the English front matter.
    (mod / "assignment-1.zh.md").write_text("# 作业 1\n\n内容。\n", encoding="utf-8")
    text = (mod / "assignment-1.md").read_text(encoding="utf-8").replace("module: KV7015", "module: KV7015\nyear: 2026-27 / Semester 1")
    (mod / "assignment-1.md").write_text(text, encoding="utf-8")
    printed.clear()
    bcn(capsys, "docpdf", str(mod))
    assert "<td>2026-27 / Semester 1</td>" in printed["assignment-1.pdf"]
    assert "<td>2026-27 / Semester 1</td>" in printed["assignment-1-zh.pdf"] and "Do the second thing." in printed["assignment-1-zh.pdf"]

    # A change to the English front matter makes the Mandarin PDF stale too.
    for f in (mod / "build").glob("*.pdf"):
        age(f, -60)
    assert _doc_pdf(tree, "KV7015", "assignment-1.zh.md")["stale"] is False
    age(mod / "assignment-1.md", -120)
    assert _doc_pdf(tree, "KV7015", "assignment-1.zh.md")["stale"] is True


def test_validate_warns_about_empty_cover_fields(tree, capsys):
    mod = tree / "KV7015"
    (mod / "assignment-1.md").write_text("# Assignment 1\n\n**Outcomes addressed.** LO1.\n", encoding="utf-8")
    code, env = bcn(capsys, "validate", str(mod))
    assert any(d["code"] == "DOC_DETAILS_MISSING" and d["level"] == "warn" for d in env["diagnostics"])
