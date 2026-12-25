"""M2 → M3 的候选函数清单（issue #5）。

把三层串成一条流水线：

    metrics.analyze_module   —— ast 静态指标（圈复杂度/嵌套深度/类型注解）
    patterns.scan_source     —— libcst 缺陷易发模式命中
    scoring.score_function   —— 静态风险 × churn 因子 × 运行时因子

读 M1 ``EvidenceStore.hotspots()`` 的 churn 给文件加权（查不到按 churn=0 处理，
``scoring.blend_churn(0) == 0.5``），产出**按 score 降序**的 ``CandidateFunction``
清单写入 ``candidate_function`` 表。该顺序即 M3 消耗符号执行预算的顺序。
"""

from __future__ import annotations

import ast
import json
import os
import warnings
from collections.abc import Iterable
from pathlib import Path

from libcst import ParserSyntaxError

from ..store import EvidenceStore
from ..types import CandidateFunction
from .metrics import FunctionMetrics, analyze_module
from .patterns import PatternHit, scan_source
from .scoring import score_function

__all__ = ["rank", "is_production_python"]

# store.hotspots() 默认 top_n=50 会截断，传一个极大值拿全量文件 churn（SQLite LIMIT）。
_HOTSPOT_LIMIT = 1_000_000


def is_production_python(rel_path: str) -> bool:
    """生产 Python 源码过滤，与 M1 ``metrics._CODE_SQL`` 同口径（POSIX 相对路径）。

    只看 ``*.py``，排除 ``tests/``、任意层的 ``*/tests/*``、根级 ``test_*``、
    ``docs/``、``examples/``。M2 定位候选函数必须与 M1 文件清单一致，否则
    两边对不上。
    """
    return (
        rel_path.endswith(".py")
        and not rel_path.startswith("tests/")
        and "/tests/" not in rel_path
        and not rel_path.startswith("test_")
        and not rel_path.startswith("docs/")
        and not rel_path.startswith("examples/")
    )


def rank(
    store: EvidenceStore,
    project: str,
    repo_dir: str | os.PathLike[str] | None = None,
    *,
    top_n: int | None = None,
    executed: Iterable[tuple[str, int]] | None = None,
) -> list[CandidateFunction]:
    """扫描 ``repo_dir`` 的生产 .py 源码，产出按 score 降序的候选函数并写入存证库。

    ``repo_dir`` 缺省为 M1 的克隆约定 ``data/repos/<repo 短名>``。
    ``executed`` 是 pysnooper 动态验证确认被执行到的 ``(path, lineno)`` 集合；
    传 ``None``（默认）时沿用 ``candidate_function`` 表里已有的
    ``executed_at_runtime`` 标记（没有旧记录则视为未执行）——否则一次普通的
    重跑 rank 会把动态验证结果全清成 False。显式传空集合可以强制清零。

    返回排序后的清单；同分按 (path, func_name, lineno) 稳定排序，保证可复现。
    目录存在但一个生产 ``.py`` 源码都没扫到时发 ``RuntimeWarning``——
    工作树被清空（``git status`` 全是 ``D``）这种情况目录仍在，若不告警会静默
    产出 0 个候选函数，报告第 6 章才会发现数据是空的。
    """
    root = Path(repo_dir) if repo_dir is not None else Path("data/repos") / project.rsplit("/", 1)[-1]
    if not root.is_dir():
        raise FileNotFoundError(f"repo_dir 不存在: {root}")

    source_files = _iter_source_files(root)
    if not source_files:
        warnings.warn(
            f"{root} 下没有找到生产 .py 源码（工作树可能被清空或仓库为空），"
            "rank() 将产出 0 个候选函数",
            RuntimeWarning,
            stacklevel=2,
        )

    executed_set = (
        _existing_executed(store, project) if executed is None else set(executed)
    )
    churn_by_path = dict(store.hotspots(project, top_n=_HOTSPOT_LIMIT))
    rows: list[CandidateFunction] = []

    for rel_path, file_path in source_files:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        funcs = analyze_module(tree, rel_path)
        if not funcs:
            continue
        try:
            hits = scan_source(source)
        except ParserSyntaxError:
            hits = []

        churn = churn_by_path.get(rel_path, 0)
        hit_by_func = _attribute_hits(funcs, hits)
        for m, pattern_hits in zip(funcs, hit_by_func):
            executed_flag = (rel_path, m.lineno) in executed_set
            breakdown = score_function(
                m,
                pattern_hits=pattern_hits,
                churn=churn,
                executed_at_runtime=executed_flag,
            )
            rows.append(
                CandidateFunction(
                    project=project,
                    path=rel_path,
                    func_name=m.func_name,
                    lineno=m.lineno,
                    cyclomatic=m.cyclomatic,
                    max_depth=m.max_depth,
                    has_type_hints=m.has_type_hints,
                    pattern_hits=pattern_hits,
                    executed_at_runtime=executed_flag,
                    score=breakdown.final,
                )
            )

    rows.sort(key=lambda r: (-r.score, r.path, r.func_name, r.lineno))
    if top_n is not None:
        rows = rows[:top_n]
    store.candidate_functions(rows)
    return rows


def _iter_source_files(root: Path) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if any(p.startswith(".") or p == "__pycache__" for p in rel.split("/")[:-1]):
            continue
        if is_production_python(rel):
            out.append((rel, path))
    out.sort(key=lambda item: item[0])
    return out


def _attribute_hits(
    funcs: list[FunctionMetrics], hits: list[PatternHit]
) -> list[tuple[str, ...]]:
    """把行号级 PatternHit 归属到所在函数（嵌套函数归最内层），去重排序。"""
    buckets: list[set[str]] = [set() for _ in funcs]
    for hit in hits:
        candidates = [
            i for i, f in enumerate(funcs)
            if f.lineno <= hit.lineno <= f.end_lineno
        ]
        if not candidates:
            continue
        innermost = min(
            candidates,
            key=lambda i: (funcs[i].end_lineno - funcs[i].lineno, -funcs[i].lineno),
        )
        buckets[innermost].add(hit.rule)
    return [tuple(sorted(b)) for b in buckets]


def _existing_executed(store: EvidenceStore, project: str) -> set[tuple[str, int]]:
    """从 ``candidate_function`` 表读回已标记 ``executed_at_runtime=True`` 的 (path, lineno)。"""
    rows = store.conn.execute(
        "SELECT path, lineno, metrics_json FROM candidate_function WHERE project = ?",
        (project,),
    ).fetchall()
    out: set[tuple[str, int]] = set()
    for row in rows:
        payload = json.loads(row["metrics_json"])
        if not isinstance(payload, dict):
            raise ValueError("candidate_function.metrics_json 不是 JSON 对象")
        if payload.get("executed_at_runtime") is True:
            out.add((row["path"], int(row["lineno"])))
    return out
