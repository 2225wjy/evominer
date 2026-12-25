"""基于 coddpiece 的关系代数分析层（M4 issue #21）。

在 ``QwertyStore.conn``（SQLite，DB-API 2.0）之上用 coddpiece 的 ``Engine`` /
``Relation`` 做选择（σ）、投影（π）、连接（⋈）与分组聚合（γ），回答
「高 churn 文件的契约违反密度是否显著高于低 churn 文件」，并给 notebook 03
提供按 verdict / confidence 分组的取数接口。本模块只读数据库，不修改 schema，
也不写任何表。

口径（报告 6.x 节与 notebook 引用同一份定义）：

- **文件 churn**：``commit_file.added + commit_file.deleted``，只统计
  ``commit_fact.is_merge = 0`` 的非 merge 提交；历史路径按
  ``QwertyStore.path_aliases()`` 归并到当前路径，与
  ``QwertyStore.hotspots(fold_renames=True)`` 一致。
- **finding 归属**：``qwerty_finding`` 没有 path 列，按 ``(project, func_name)``
  连接 ``candidate_function`` 取得 path；同名函数出现在多个文件时按 path 字典序
  取最小者，保证一条 finding 只归属一个文件。找不到候选文件的 finding 计入
  ``unattributed_findings``，不进入分桶。
- **高 / 低 churn 分桶**：阈值默认取项目内全部文件 churn 的中位数；
  ``churn > 0 且 churn >= 阈值`` 为 ``high``，其余为 ``low``。阈值可用
  ``threshold`` 显式覆盖。
- **契约违反密度**：``findings_per_file = 桶内 findings 数 / 桶内文件数``，
  桶内无文件时记 0.0。
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from coddpiece import Engine, count, min_, sum_

from ..store import QwertyStore

if TYPE_CHECKING:
    from coddpiece.aggregates import AggSpec
    from coddpiece.predicates import PredicateNode
    from coddpiece.relation import BaseRelation

__all__ = [
    "ChurnBucket",
    "ChurnDensityReport",
    "FileChurn",
    "QualityAlgebra",
    "VerdictGroup",
    "churn_finding_density",
    "file_churn_table",
    "verdict_summary",
]


@dataclass(frozen=True)
class FileChurn:
    """一个文件（路径已归并重命名）的非 merge churn 与归属 finding 数。"""

    path: str
    added: int
    deleted: int
    churn: int
    findings: int


@dataclass(frozen=True)
class ChurnBucket:
    """高 / 低 churn 分桶的汇总。"""

    label: Literal["high", "low"]
    files: int
    churn: int
    findings: int
    findings_per_file: float


@dataclass(frozen=True)
class ChurnDensityReport:
    """一个项目的高 / 低 churn 文件契约违反密度对比。"""

    project: str
    threshold: float
    median_churn: float
    files: int
    findings: int
    unattributed_findings: int
    high: ChurnBucket
    low: ChurnBucket


@dataclass(frozen=True)
class VerdictGroup:
    """按 project / verdict / confidence 分组后的 finding 计数。"""

    project: str
    verdict: str
    confidence: str
    findings: int


class QualityAlgebra:
    """把 ``QwertyStore.conn`` 适配成 coddpiece 关系代数表达式。

    只暴露读操作需要的算子；``collect`` 统一把 ``sqlite3.Row`` 转成普通元组，
    其余方法与 coddpiece 同名同义（选择 / 投影 / 自然连接 / 等值连接 / 分组）。
    """

    def __init__(self, store: QwertyStore) -> None:
        self.store = store
        self.engine = Engine(store.conn)

    def relation(self, table: str) -> BaseRelation:
        return self.engine.relation(table)

    def select(self, relation: BaseRelation, predicate: PredicateNode) -> BaseRelation:
        return relation.select(predicate)

    def project(self, relation: BaseRelation, *attrs: str) -> BaseRelation:
        return relation.project(*attrs)

    def join(self, left: BaseRelation, right: BaseRelation) -> BaseRelation:
        return left.join(right)

    def equijoin(
        self,
        left: BaseRelation,
        right: BaseRelation,
        left_attr: str,
        right_attr: str,
    ) -> BaseRelation:
        return left.equijoin(right, left_attr, right_attr)

    def group(self, relation: BaseRelation, *keys: str, **aggs: AggSpec) -> BaseRelation:
        return relation.group(*keys, **aggs)

    def collect(self, relation: BaseRelation) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in relation.collect()]

    def sql(self, relation: BaseRelation) -> str:
        return relation.sql()


def _require_project(project: str) -> None:
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project 不能为空")


def _finding_attribution(
    qa: QualityAlgebra,
    project: str,
    aliases: dict[str, str],
) -> tuple[dict[str, set[int]], set[int]]:
    """返回 (归并路径 → finding id 集合, 项目内全部 finding id 集合)。"""
    candidates = qa.relation("candidate_function")
    cand_rows = qa.project(
        qa.select(candidates, candidates.attr("project") == project),
        "project",
        "func_name",
        "path",
    )
    cand_one = qa.group(cand_rows, "project", "func_name", path=min_("path"))

    findings = qa.relation("qwerty_finding")
    finding_rows = qa.project(
        qa.select(findings, findings.attr("project") == project),
        "id",
        "project",
        "func_name",
    )
    joined = qa.join(finding_rows, cand_one)

    ids_by_path: dict[str, set[int]] = {}
    for finding_id, _project, _func_name, path in qa.collect(joined):
        canon = aliases.get(path, path)
        ids_by_path.setdefault(canon, set()).add(int(finding_id))
    all_ids = {int(row[0]) for row in qa.collect(finding_rows)}
    return ids_by_path, all_ids


def _collect_file_churn(
    store: QwertyStore,
    project: str,
) -> tuple[list[FileChurn], int]:
    """返回 (按 churn 降序排列的文件表, 未归属到任何 churn 文件的 finding 数)。"""
    qa = QualityAlgebra(store)
    commit_files = qa.relation("commit_file")
    commit_facts = qa.relation("commit_fact")

    files = qa.project(
        qa.select(commit_files, commit_files.attr("project") == project),
        "sha",
        "project",
        "path",
        "added",
        "deleted",
    )
    non_merge = qa.project(
        qa.select(
            commit_facts,
            (commit_facts.attr("project") == project) & (commit_facts.is_merge == 0),
        ),
        "sha",
        "project",
    )
    joined = qa.join(files, non_merge)
    grouped = qa.group(joined, "path", added=sum_("added"), deleted=sum_("deleted"))

    aliases = store.path_aliases(project)
    totals: dict[str, list[int]] = {}
    for path, added, deleted in qa.collect(grouped):
        canon = aliases.get(path, path)
        bucket = totals.setdefault(canon, [0, 0])
        bucket[0] += int(added or 0)
        bucket[1] += int(deleted or 0)

    ids_by_path, all_finding_ids = _finding_attribution(qa, project, aliases)
    rows: list[FileChurn] = []
    attributed_ids: set[int] = set()
    for path in sorted(totals, key=lambda p: (-(totals[p][0] + totals[p][1]), p)):
        added, deleted = totals[path]
        ids = ids_by_path.get(path, set())
        attributed_ids |= ids
        rows.append(
            FileChurn(
                path=path,
                added=added,
                deleted=deleted,
                churn=added + deleted,
                findings=len(ids),
            )
        )
    return rows, len(all_finding_ids - attributed_ids)


def file_churn_table(store: QwertyStore, project: str) -> list[FileChurn]:
    """一个项目每个文件的 churn 与归属 finding 数，按 churn 降序、path 升序。"""
    _require_project(project)
    rows, _ = _collect_file_churn(store, project)
    return rows


def churn_finding_density(
    store: QwertyStore,
    project: str,
    *,
    threshold: int | float | None = None,
) -> ChurnDensityReport:
    """比较高 churn 与低 churn 文件的契约违反密度。

    ``threshold`` 缺省取项目内文件 churn 的中位数；显式传入时必须是非负数。
    项目没有非 merge 提交记录时返回全零结果（不抛错）。
    """
    _require_project(project)
    if threshold is not None and (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or threshold < 0
    ):
        raise ValueError("threshold 必须是非负数")

    rows, unattributed = _collect_file_churn(store, project)
    churn_values = sorted(row.churn for row in rows)
    median_churn = float(statistics.median(churn_values)) if churn_values else 0.0
    cut = float(threshold) if threshold is not None else median_churn

    high_rows = [row for row in rows if row.churn > 0 and row.churn >= cut]
    low_rows = [row for row in rows if not (row.churn > 0 and row.churn >= cut)]

    def _bucket(label: Literal["high", "low"], subset: list[FileChurn]) -> ChurnBucket:
        files = len(subset)
        findings = sum(row.findings for row in subset)
        return ChurnBucket(
            label=label,
            files=files,
            churn=sum(row.churn for row in subset),
            findings=findings,
            findings_per_file=(findings / files) if files else 0.0,
        )

    return ChurnDensityReport(
        project=project,
        threshold=cut,
        median_churn=median_churn,
        files=len(rows),
        findings=sum(row.findings for row in rows),
        unattributed_findings=unattributed,
        high=_bucket("high", high_rows),
        low=_bucket("low", low_rows),
    )


def verdict_summary(store: QwertyStore, project: str | None = None) -> list[VerdictGroup]:
    """按 project / verdict / confidence 分组统计 finding 数（可按项目过滤）。"""
    if project is not None:
        _require_project(project)
    qa = QualityAlgebra(store)
    findings = qa.relation("qwerty_finding")
    filtered = (
        qa.select(findings, findings.attr("project") == project)
        if project is not None
        else findings
    )
    grouped = qa.group(filtered, "project", "verdict", "confidence", findings=count())
    groups = [
        VerdictGroup(
            project=str(group_project),
            verdict=str(verdict),
            confidence=str(confidence),
            findings=int(n),
        )
        for group_project, verdict, confidence, n in qa.collect(grouped)
    ]
    return sorted(groups, key=lambda g: (g.project, g.verdict, g.confidence))
