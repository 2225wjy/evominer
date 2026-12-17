"""跨模块数据类（接口冻结文件）。

改动本文件必须走 PR 并在 issue 中通知全组 —— 见 docs/接口约定.md。
全部为 frozen dataclass：跨模块传裸 dict 会让字段拼写错误在运行时才暴露。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

Verdict = Literal["real_bug", "bad_contract", "tool_limitation", "duplicate"]
Confidence = Literal["high", "medium", "low"]


@dataclass(frozen=True)
class CommitFact:
    """一条提交事实，由 M1 产出。

    `files` 元素为 (path, added, deleted)。`is_merge` 必须单独记录：合并提交本身
    不产生 numstat，若按普通提交计入变更量会把热点文件算高数倍。
    """

    sha: str
    project: str
    author: str
    ts: datetime
    message: str
    is_bugfix: bool
    added: int
    deleted: int
    files: tuple[tuple[str, int, int], ...] = ()
    is_merge: bool = False
    parent_count: int = 1
    # 判定审计：报告要同时给"仅强规则"与"含裸 fix 弱规则"两个口径，
    # 并且要能抽样人工复核精确率，所以规则名必须落库，不能只留一个布尔。
    bugfix_strong: bool = False
    bugfix_rules: tuple[str, ...] = ()

    @property
    def churn(self) -> int:
        return self.added + self.deleted


@dataclass(frozen=True)
class IssueRecord:
    """一条 issue 事实，由 M1 产出。

    `closing_pr` 来自 REST timeline 或 issue 页 HTML 侧栏（API 字段不全时由 bs4 补齐），
    它是"修复间隔"指标的唯一可靠依据；`body_langs` 是正文代码块使用的语言分布，
    只有渲染后的 HTML 才拿得到。
    """

    project: str
    issue_no: int
    title: str
    state: str
    is_bug: bool
    opened_at: datetime
    body: str
    labels: tuple[str, ...] = ()
    closed_at: datetime | None = None
    closing_pr: int | None = None
    body_langs: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CandidateFunction:
    """M2 产出的高风险函数，M3 按 score 降序消耗符号执行预算。"""

    project: str
    path: str
    func_name: str
    lineno: int
    cyclomatic: int
    max_depth: int
    has_type_hints: bool
    pattern_hits: tuple[str, ...]
    executed_at_runtime: bool
    score: float


@dataclass(frozen=True)
class Qwerty:
    """一条缺陷发现记录 —— 课程要求命名为 qwerty 的核心实体。

    `counterexample` 必须是可直接 exec 的 Python 片段，否则报告里的 bug 无法复现。
    `verdict` 为 duplicate 时表示与已有发现重复，用于避免同一根因重复计入统计。
    """

    run_id: str
    project: str
    func_name: str
    contract_src: str
    counterexample: str
    verdict: Verdict
    confidence: Confidence
    upstream_issue: str | None = None
    created_at: datetime = field(default_factory=datetime.now)
