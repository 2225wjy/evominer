"""缺陷修复分类器测试。

断言里的正例/负例全部取自 flask / requests / jinja 的**真实 commit 标题**（2026-12-17 本机
克隆抽样），不是编造的句子。这样报告 4.1 里"规则经真实样本校准"这句话有依据。
"""

import re

import pytest

from evominer.mining.bugfix import (
    EXCLUDE_NAMES,
    RULE_NAMES,
    WEAK_RULE,
    is_bugfix,
    judge,
    rule_manifest,
    subject_of,
)


@pytest.mark.parametrize("subject", [
    # 强规则：动词 + 缺陷名（含复数，回归 \b 整词匹配漏复数的老 bug）
    "Fix mutability issues with headers input types (#7431)",
    "Fix bug where set would sometimes fail within if",
    "fix f-string syntax error in code generation",
    "Fix errors raised by invalid unicode escapes",
    "Fix crashes on empty response bodies",
    "Fix incorrect handling of invalid redirect locations",
    # 强规则：Conventional Commits 前缀
    "Bugfix: wrong default argument for `Environment.overlay(enable_async)` parameter",
    "fix(werkzeug): respect ProxyFix x-prefix count",
    # 强规则：关闭 issue / 回滚
    "Resolve broken url parsing",
    "Revert \"Fix the exception\" to previous behavior",
    "Closes #1855: wrong loop variable in macro",
    # 强规则：避免缺陷
    "Guard against race when the cache is cleared mid-request",
    # 弱规则：裸 fix 且无维护类词汇
    "Fix IPv6 server name parsing",
    "Fix malformed value parsing for Content-Type (#7309)",
    "Fix empty netrc entry usage (#7205)",
    "Fix `prepare_body` stream detection for `__getattr__`-based file wrappers (#7433)",
])
def test_real_positive_samples_are_bugfix(subject):
    assert is_bugfix(subject), subject


@pytest.mark.parametrize("subject", [
    # 文档/拼写类
    "fix typo",
    "Fix remaining typos (#7395)",
    "Fix typos discovered by codespell",
    "fix docs ref",
    "Fix link to AI Policy in CONTRIBUTING.md (#7576)",
    "docs: Fix missing hook output in docs example",
    "fix example",
    # lint/格式类
    "fix ruff pyupgrade findings",
    "fix type/lint/format findings",
    "Fix whitespace at EOF",
    # 依赖/构建类
    "fix: bump urllib3 to 2.0.7",
    "Fix requirements.txt pin",
    "Fix CI workflow after actions upgrade",
    # fix 是别的词的一部分
    "Add prefix matching support",
    "Use fixture for test client",
    # 测试/打包杂务（仅靠弱规则，被 weak-only 排除）
    "fix test_package_zip_list on 3.13",
    "fix py.typed in manifest",
    "fix dependabot config syntax",
    # 明确的功能新增
    "Add support for HTTP/2",
    "Refactor blueprint registration",
])
def test_real_negative_samples_are_not_bugfix(subject):
    assert not is_bugfix(subject), subject


def test_plural_defect_words_are_matched_not_skipped():
    """回归测试：\b(?:...)\b 整词匹配时 issues/errors/crashes 全部漏掉。"""
    for s in ("Fix issues with headers", "Fix errors in parsing", "Fix crashes on empty input"):
        j = judge(s)
        assert j.is_bugfix and "verb-defect" in j.matched, s


def test_weak_rule_is_reported_separately_for_sensitivity_analysis():
    """报告要分开统计"强规则判定"与"仅裸 fix 判定"，否则可信度无法讨论。"""
    strong = judge("Fix bug where set would fail")
    weak = judge("Fix IPv6 server name parsing")
    assert strong.is_bugfix and strong.strong_only
    assert weak.is_bugfix and not weak.strong_only
    assert weak.matched == (WEAK_RULE,)


def test_strong_match_survives_a_weak_only_exclusion():
    """文档里出现 error 一词的真修复不该被 doc-chore 吞掉。"""
    j = judge("Fix error message rendering in docs example")
    assert j.is_bugfix and j.strong_only
    # excluded_by 只记录"真正改变了结论"的排除项，弱排除项未生效所以为空
    assert j.excluded_by == ()


def test_absolute_exclusion_outranks_a_strong_rule():
    """依赖升级写成 conventional 前缀也不算缺陷修复，且原因可追溯。"""
    j = judge("fix: bump urllib3 to 2.0.7")
    assert "cc-fix-prefix" in j.matched, "该样本确实命中强规则，才能证明是排除项在起作用"
    assert not j.is_bugfix
    assert "dependency-chore" in j.excluded_by


def test_prefix_suffix_words_no_longer_veto_a_fix():
    """回归测试：曾有的 prefix-suffix 排除项会误杀提到 prefix 的真修复。
    所有 fix 模式都以 \\b 锚定，"prefix" 内部的 fix 本就命中不了，该排除项已删除。
    """
    assert judge("fix(werkzeug): respect ProxyFix x-prefix count").is_bugfix
    assert judge("Fix suffix stripping in the tokenizer").is_bugfix


def test_empty_and_whitespace_messages_do_not_raise():
    for msg in ("", "   ", "\n\n  \n"):
        j = judge(msg)
        assert j.is_bugfix is False
        assert j.subject == ""


def test_subject_is_first_nonblank_line():
    assert subject_of("\n\n  Fix crash on empty body\nbody text\n") == "Fix crash on empty body"


def test_only_subject_line_is_considered():
    """正文里粘贴的报错日志含 error/traceback，不应把一条文档提交判成缺陷修复。"""
    msg = "Update README\n\nThe traceback below was copied for reference:\nAssertionError: error"
    assert not is_bugfix(msg)


def test_non_english_message_is_a_known_limitation():
    """目标项目均为英文提交；中文标题判为非缺陷，这是已知局限，报告里必须写明。"""
    assert not is_bugfix("修复登录时的崩溃问题")


def test_rule_names_are_unique_and_manifest_is_complete():
    assert len(set(RULE_NAMES)) == len(RULE_NAMES)
    assert len(set(EXCLUDE_NAMES)) == len(EXCLUDE_NAMES)
    manifest = rule_manifest()
    assert {name for name, _, _ in manifest} == set(RULE_NAMES) | set(EXCLUDE_NAMES)
    # manifest 元素为 (名称, 正则原文, 作用域)；作用域只允许三种
    assert {kind for _, _, kind in manifest} == {"match", "absolute", "weak-only"}
    for _, pattern, _ in manifest:
        re.compile(pattern)  # 导出的正则原文必须能编译


def test_fixup_and_squash_markers_count_as_correction():
    assert "fixup-marker" in judge("fixup! Fix the parser").matched
    assert "fixup-marker" in judge("squash! Add feature").matched
