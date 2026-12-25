"""分析能力度量：符号执行触达函数与触达行占比（M4 issue #20）。

与「平台自身质量」的行覆盖率门禁不同，这里量的是分析能力 —— 目标项目里
有多少候选函数/多少可执行行真正被 M3 的契约注入与符号执行触达。报告 5.x 节
与 notebook 直接引用同一份口径：

- **候选函数**：``candidate_function`` 表中该项目的全部行（M2 产出）。
- **执行记录**：优先读 M3 ``hunt`` 的检查点
  ``<output_root>/<project>/hunt-<run_id>.json`` 里的 ``outcomes``；给定 ``run_id``
  时只读该次运行，未给定时合并该项目目录下全部检查点。没有检查点时退回读
  ``qwerty_finding``（按 ``func_name`` 匹配候选；不同路径的同名函数会被同时计为
  触达，属保守上界），并在 ``source`` 中如实标注。
- **触达判定**：检查点里只有真正跑到 crosshair 的状态才算触达：``saved`` /
  ``duplicate`` / ``no_counterexample`` / ``tool_limitation`` /
  ``minimization_error`` / ``verdict_error``；``source_error``、``no_contracts``
  与 ``execution_error`` 不算（未进入符号执行或环境失败）。
- **函数触达率**：``function_reach = 触达函数数 / 候选函数数``，触达记录与候选
  按 ``(path, func_name, lineno)`` 匹配去重；分母为 0 时记 0.0。
- **行触达率**：行数取 ``coverage.parser.PythonParser.statements`` 的可执行语句
  行口径，行号只在单文件内有意义，跨文件按 ``(path, line)`` 计数。``total_lines``
  是候选所在文件的可执行语句行并集；``reached_lines`` 是触达函数
  ``[lineno, end_lineno]`` 范围内的可执行语句行并集；
  ``line_reach = reached_lines / total_lines``，分母为 0 时记 0.0。

本模块只读数据库与源码，不修改 schema，也不写任何表。
"""

from __future__ import annotations

import ast
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from coverage.parser import PythonParser

from ..store import QwertyStore

__all__ = [
    "REACHED_STATUSES",
    "ReachError",
    "ReachReport",
    "measure_reach",
]

# 真正进入符号执行（crosshair）的 hunt 状态；source_error / no_contracts /
# execution_error 不在其中。
REACHED_STATUSES: frozenset[str] = frozenset(
    {
        "saved",
        "duplicate",
        "no_counterexample",
        "tool_limitation",
        "minimization_error",
        "verdict_error",
    }
)

# 与 qwerty/contracts/hunt.py 的 _PROJECT_UNSAFE / _SAFE_RUN_ID / _checkpoint_path
# 保持一致；若那边改了命名，这里会退回 qwerty_finding 来源而不是读错文件。
_PROJECT_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_SAFE_RUN_ID = re.compile(r"[^A-Za-z0-9_.-]+")


class ReachError(ValueError):
    """候选路径非法或检查点无法解析时抛出。"""


@dataclass(frozen=True)
class ReachReport:
    """一个项目（可选限定到某个 run_id）的分析能力度量结果。"""

    project: str
    run_id: str | None
    source: Literal["checkpoint", "findings"]
    candidates: int
    reached_functions: int
    function_reach: float
    candidate_files: int
    total_lines: int
    reached_lines: int
    line_reach: float
    outcome_counts: dict[str, int] = field(default_factory=dict)


def _project_key(project: str) -> str:
    cleaned = _PROJECT_UNSAFE.sub("__", project).strip("._")
    return cleaned or "project"


def _checkpoint_path(output_root: Path, project: str, run_id: str) -> Path:
    safe_run = _SAFE_RUN_ID.sub("_", run_id).strip("._")[:80] or "run"
    return output_root / _project_key(project) / f"hunt-{safe_run}.json"


def _relative_parts(raw_path: str) -> tuple[str, ...]:
    normalized = raw_path.replace("\\", "/")
    path = PurePosixPath(normalized)
    if not normalized or path.is_absolute() or not path.parts or ".." in path.parts:
        raise ReachError(f"候选路径必须是仓库内相对路径：{raw_path!r}")
    return path.parts


def _read_checkpoint_outcomes(path: Path) -> list[tuple[str, str, int, str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReachError(f"检查点无法读取或不是合法 JSON：{path}（{exc}）") from exc
    items = payload.get("outcomes") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ReachError(f"检查点缺少 outcomes 列表：{path}")
    parsed: list[tuple[str, str, int, str]] = []
    for item in items:
        try:
            parsed.append(
                (
                    str(item["path"]),
                    str(item["func_name"]),
                    int(item["lineno"]),
                    str(item["status"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ReachError(f"检查点 outcome 字段不完整：{path}（{item!r}）") from exc
    return parsed


def _collect_execution_records(
    store: QwertyStore,
    project: str,
    run_id: str | None,
    output_root: Path,
) -> tuple[Literal["checkpoint", "findings"], list[tuple[str, str, int, str]] | set[str]]:
    """返回 (来源, 检查点触达记录列表 或 findings 的 func_name 集合)。"""
    checkpoint_files: list[Path]
    if run_id is not None:
        candidate = _checkpoint_path(output_root, project, run_id)
        checkpoint_files = [candidate] if candidate.is_file() else []
    else:
        project_dir = output_root / _project_key(project)
        checkpoint_files = sorted(project_dir.glob("hunt-*.json")) if project_dir.is_dir() else []

    if checkpoint_files:
        records: list[tuple[str, str, int, str]] = []
        for path in checkpoint_files:
            records.extend(_read_checkpoint_outcomes(path))
        return "checkpoint", records

    sql = "SELECT DISTINCT func_name FROM qwerty_finding WHERE project = ?"
    params: list[str] = [project]
    if run_id is not None:
        sql += " AND run_id = ?"
        params.append(run_id)
    rows = store.conn.execute(sql, params).fetchall()
    return "findings", {str(row[0]) for row in rows}


def _function_spans(text: str) -> dict[tuple[str, int], int]:
    tree = ast.parse(text)
    spans: dict[tuple[str, int], int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spans[(node.name, node.lineno)] = node.end_lineno or node.lineno
    return spans


def _executable_lines(text: str, filename: str) -> set[int]:
    parser = PythonParser(text=text, filename=filename)
    parser.parse_source()
    return set(parser.statements)


def measure_reach(
    store: QwertyStore,
    project: str,
    *,
    run_id: str | None = None,
    repo_dir: str | os.PathLike[str] | None = None,
    output_root: str | os.PathLike[str] = "contracts_out",
) -> ReachReport:
    """度量一个项目（可限定 ``run_id``）的符号执行触达函数数与触达行占比。

    ``repo_dir`` 缺省沿用 M1/M2 约定 ``data/repos/<repo 短名>``。数据库没有该
    项目的候选函数时不读取源码仓库，直接返回全零结果；有候选但目录不存在时
    抛 ``FileNotFoundError``。缺失或无法解析的源文件会被跳过（仍计入候选函数
    分母），不会中断度量。
    """
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project 不能为空")
    output = Path(output_root)

    rows = store.conn.execute(
        "SELECT path, func_name, lineno FROM candidate_function WHERE project = ? "
        "ORDER BY path, func_name, lineno",
        (project,),
    ).fetchall()
    candidates = [(str(r[0]), str(r[1]), int(r[2])) for r in rows]
    candidate_set = set(candidates)
    candidate_files = len({path for path, _, _ in candidates})

    source, records = _collect_execution_records(store, project, run_id, output)
    if source == "checkpoint":
        assert isinstance(records, list)
        outcome_counts = dict(Counter(status for _, _, _, status in records))
        reached_keys = {
            (path, func_name, lineno)
            for path, func_name, lineno, status in records
            if status in REACHED_STATUSES
        }
    else:
        assert isinstance(records, set)
        outcome_counts = {"finding": len(records)} if records else {}
        reached_keys = {key for key in candidate_set if key[1] in records}
    matched_reached = reached_keys & candidate_set

    if not candidates:
        return ReachReport(
            project=project,
            run_id=run_id,
            source=source,
            candidates=0,
            reached_functions=0,
            function_reach=0.0,
            candidate_files=0,
            total_lines=0,
            reached_lines=0,
            line_reach=0.0,
            outcome_counts=outcome_counts,
        )

    root = Path(repo_dir) if repo_dir is not None else Path("data/repos") / project.rsplit("/", 1)[-1]
    if not root.is_dir():
        raise FileNotFoundError(f"repo_dir 不存在: {root}")
    root_resolved = root.resolve()

    spans_by_path: dict[str, dict[tuple[str, int], int]] = {}
    lines_by_path: dict[str, set[int]] = {}
    for path in sorted({path for path, _, _ in candidates}):
        parts = _relative_parts(path)
        source_path = root.joinpath(*parts)
        try:
            resolved = source_path.resolve()
            if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
                continue
            text = resolved.read_text(encoding="utf-8")
            spans = _function_spans(text)
            executable = _executable_lines(text, str(resolved))
        except (OSError, UnicodeError, SyntaxError, ValueError):
            continue
        spans_by_path[path] = spans
        lines_by_path[path] = executable

    all_lines: set[tuple[str, int]] = set()
    for path, executable in lines_by_path.items():
        all_lines |= {(path, line) for line in executable}

    reached_line_set: set[tuple[str, int]] = set()
    for path, func_name, lineno in matched_reached:
        end_lineno = spans_by_path.get(path, {}).get((func_name, lineno))
        if end_lineno is None:
            continue
        reached_line_set |= {
            (path, line)
            for line in lines_by_path.get(path, set())
            if lineno <= line <= end_lineno
        }

    total_lines = len(all_lines)
    reached_lines = len(reached_line_set)
    return ReachReport(
        project=project,
        run_id=run_id,
        source=source,
        candidates=len(candidates),
        reached_functions=len(matched_reached),
        function_reach=(len(matched_reached) / len(candidates)) if candidates else 0.0,
        candidate_files=candidate_files,
        total_lines=total_lines,
        reached_lines=reached_lines,
        line_reach=(reached_lines / total_lines) if total_lines else 0.0,
        outcome_counts=outcome_counts,
    )
