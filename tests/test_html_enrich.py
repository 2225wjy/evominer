"""bs4 补齐层测试。

HTML 片段按 GitHub 实际渲染结构（`div.highlight.highlight-source-python`）与常见兜底结构
（`code.language-python`、`data-lang`）手写，因此这些用例同时是"改版兜底策略"的回归网。
"""

import pytest

from evominer.mining.html_enrich import (
    extract_code_block_langs,
    issue_page_url,
    report_shape,
)

GH_PY_AND_SHELL = """
<div class="markdown-body">
  <p>Calling <code>flask.url_for</code> blows up.</p>
  <div class="highlight highlight-source-python notranslate position-relative overflow-auto" dir="auto">
    <pre><span class="pl-k">import</span> flask\napp <span class="pl-k">=</span> flask.Flask(__name__)</pre>
  </div>
  <div class="highlight highlight-source-shell notranslate"><pre>pip install flask==3.0.0</pre></div>
</div>
"""

CODE_ELEMENT_FALLBACK = """
<div class="highlight"><pre><code class="language-python">def f():\n    return 1
</code></pre></div>
"""

DATA_LANG_FALLBACK = """<div class="highlight"><div data-lang="yaml"><pre>a: 1</pre></div></div>"""

NO_CODE = """<div class="markdown-body"><p>It is slow when I click the button.</p></div>"""

PLAINTEXT_ONLY = """
<div class="highlight highlight-source-text notranslate"><pre>some log output</pre></div>
"""

TRACEBACK_HTML = """
<div class="markdown-body">
  <div class="highlight highlight-source-python notranslate"><pre>raise ValueError()</pre></div>
</div>
"""

TRACEBACK_MD = "Steps:\n```\nTraceback (most recent call last):\n  File \"x.py\", line 1\nValueError\n```\n"

REPL_MD = ">>> import requests\n>>> requests.get('http://x')\nConnectionError\n"


def test_github_primary_markup():
    assert extract_code_block_langs(GH_PY_AND_SHELL) == ("python", "shell")


def test_code_element_class_fallback():
    assert extract_code_block_langs(CODE_ELEMENT_FALLBACK) == ("python",)


def test_data_lang_attribute_fallback():
    assert extract_code_block_langs(DATA_LANG_FALLBACK) == ("yaml",)


def test_no_code_block_returns_empty_not_a_guess():
    """识别不出就返回空 —— 若默认成 python，"带复现代码的报告占比"会被悄悄抬高。"""
    assert extract_code_block_langs(NO_CODE) == ()
    assert extract_code_block_langs("") == ()


def test_duplicate_langs_are_deduplicated_once():
    html = GH_PY_AND_SHELL + GH_PY_AND_SHELL
    assert extract_code_block_langs(html) == ("python", "shell")


def test_report_shape_counts_blocks_and_runnable_repro():
    shape = report_shape(GH_PY_AND_SHELL, "raw markdown")
    assert shape.langs == ("python", "shell")
    assert shape.code_block_count == 2
    assert shape.has_runnable_repro is True
    assert shape.has_traceback is False
    assert shape.body_chars > 0


def test_plaintext_only_block_is_not_a_runnable_repro():
    shape = report_shape(PLAINTEXT_ONLY, "some log output")
    assert shape.langs == ("text",)
    assert shape.has_runnable_repro is False


def test_traceback_in_markdown_counts_as_repro_even_without_lang_tag():
    shape = report_shape(NO_CODE, TRACEBACK_MD)
    assert shape.has_traceback is True
    assert shape.has_runnable_repro is True


def test_repl_session_is_detected():
    shape = report_shape(NO_CODE, REPL_MD)
    assert shape.has_repl_session is True
    assert shape.has_runnable_repro is True


def test_html_falls_back_to_text_when_markdown_missing():
    """没有原始 Markdown 时改用渲染文本，语言标签与字数都要仍然算得出来。"""
    shape = report_shape(TRACEBACK_HTML)
    assert shape.langs == ("python",)
    assert shape.code_block_count == 1
    assert shape.body_chars > 0, "应从 HTML 文本而非空的 markdown 里取到正文"
    assert "python" in shape.as_row()
    assert report_shape("<div>x</div>", TRACEBACK_MD).has_traceback is True


def test_non_code_languages_never_make_a_report_look_reproducible():
    shape = report_shape(PLAINTEXT_ONLY, "just words")
    assert shape.langs == ("text",)
    assert shape.has_repl_session is False


def test_issue_page_url_shape():
    assert issue_page_url("pallets/flask", 42) == "https://github.com/pallets/flask/issues/42"


@pytest.mark.parametrize("bad", [None, "", "<", "<div", "not html at all"])
def test_degraded_input_does_not_raise(bad):
    """GitHub 改版或拿到半截 HTML 时，宁可返回空特征也不能让整条流水线崩掉。"""
    result = extract_code_block_langs(bad or "")
    assert isinstance(result, tuple)
    shape = report_shape(bad or "")
    assert isinstance(shape.langs, tuple) and shape.has_runnable_repro is False
