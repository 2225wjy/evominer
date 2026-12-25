"""M2 任务 5：用 pysnooper 动态追踪验证候选函数被执行（issue #7）。

候选清单是静态打分出来的；这里用 ``pysnooper.snoop()`` 跑一遍目标项目的测试套件
（或任意 callable），记录**实际执行到的源码行**，再按 ``[lineno, end_lineno]``
归属回函数。

闭环：
- 命中的函数 ``executed_at_runtime=True``，``scoring.score_function`` 用 1.0 因子
- 未命中的沿用 0.5 降权因子（死代码不值得优先花符号执行预算）

pysnooper 的上下文管理器默认只跟踪 ``with`` 块所在帧；需要 ``depth=N`` 才能
追到被调函数。逐帧全量追踪 pytest 很重（小套件也要几秒），所以:
- ``trace_callable(fn, ...)`` 直接追踪一个 callable（快，单元测试主力）
- ``trace_pytest(repo_dir, ...)`` 在当前进程里跑 pytest.main（depth 默认 60，
  覆盖 pytest 调测试函数再到被测函数的调用栈深度）
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pysnooper

from ..store import EvidenceStore
from ..types import CandidateFunction
from .metrics import analyze_module
from .ranking import is_production_python, rank

__all__ = [
    "TraceResult",
    "trace_callable",
    "trace_pytest",
    "functions_executed",
    "apply_trace",
    "execution_stats",
]

# 一行 pysnooper 输出：可选时间戳 + 事件名 + 行号 + 源码。
# 例：`23:26:45.605730 line         2     return x + 1`
_EVENT_RE = re.compile(
    r"^(?:\d{2}:\d{2}:\d{2}\.\d+\s+)?(call|line|return|exception)\s+(\d+)\b"
)
_SOURCE_MARK = "Source path:..."


@dataclass(frozen=True)
class TraceResult:
    """一次动态追踪的结果。

    - ``executed_lines``：所有执行到行的 (源文件路径, 行号) 集合（含 call/line/return）
    - ``called_lines``：仅 ``call`` 事件的 (路径, 行号) 集合。模块导入时 ``def``
      语句本身会触发 ``line`` 事件但不能证明函数被调用过，所以需要与
      ``called_lines`` 区分，避免把未调用的函数误判为「触达」。
    """

    executed_lines: frozenset[tuple[str, int]] = field(default_factory=frozenset)
    called_lines: frozenset[tuple[str, int]] = field(default_factory=frozenset)
    exit_code: int | None = None


class _SnoopSink:
    """pysnooper 的 output 流：逐行解析 ``Source path`` 与行号事件。"""

    def __init__(self) -> None:
        self._current: str | None = None
        self._buffer = ""
        self.lines: dict[str, set[int]] = {}
        self.calls: dict[str, set[int]] = {}

    def write(self, chunk: str) -> None:
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._handle(line)

    def _handle(self, raw: str) -> None:
        text = raw.strip()
        if text.startswith(_SOURCE_MARK):
            path = text[len(_SOURCE_MARK):].strip()
            # 不用 normalize=True：那样 Source path 只剩 basename，无法归属到仓库文件
            self._current = None if path.startswith("<") else path
            return
        if self._current is None:
            return
        m = _EVENT_RE.match(text)
        if m:
            event, lineno = m.group(1), int(m.group(2))
            self.lines.setdefault(self._current, set()).add(lineno)
            if event == "call":
                self.calls.setdefault(self._current, set()).add(lineno)

    def result(self, exit_code: int | None = None) -> TraceResult:
        flat = frozenset(
            (path, lineno)
            for path, linenos in self.lines.items()
            for lineno in linenos
        )
        called = frozenset(
            (path, lineno)
            for path, linenos in self.calls.items()
            for lineno in linenos
        )
        return TraceResult(executed_lines=flat, called_lines=called, exit_code=exit_code)


def trace_callable(
    fn: Callable[..., Any], *args: Any, depth: int = 10, **kwargs: Any
) -> TraceResult:
    """在 ``pysnooper.snoop()`` 下调用 ``fn(*args, **kwargs)``，返回执行行集合。"""
    sink = _SnoopSink()
    with pysnooper.snoop(output=sink, depth=depth, color=False):
        fn(*args, **kwargs)
    return sink.result()


def trace_pytest(
    repo_dir: str | os.PathLike[str], *pytest_args: str, depth: int = 60
) -> TraceResult:
    """在 ``pysnooper.snoop()`` 下跑目标项目的 pytest 套件，返回执行行集合。

    ``repo_dir`` 加入 ``sys.path`` 后跑 ``pytest.main``，追完后恢复原状；
    **存在 ``<repo_dir>/src`` 时把 src 目录也放到最前**——jinja/flask/requests
    都是 src 布局（包在 ``src/<pkg>`` 下），只加仓库根会让测试 import 到
    site-packages 里的同名包而不是仓库源码，追踪结果归属不到候选函数。
    返回的 ``exit_code`` 是 pytest 退出码（0 表示全部通过，1 表示有失败，
    5 表示没有收集到测试）。追踪本身不影响测试结果。
    """
    import pytest

    root = Path(repo_dir).resolve()
    paths = [str(root)]
    src = root / "src"
    if src.is_dir():
        paths.insert(0, str(src))
    added = [p for p in paths if p not in sys.path]
    for p in reversed(added):
        sys.path.insert(0, p)

    sink = _SnoopSink()
    try:
        with pysnooper.snoop(output=sink, depth=depth, color=False):
            code = int(pytest.main([
                str(root),
                "-q",
                "-p",
                "no:cacheprovider",
                "-W",
                "ignore",
                *pytest_args,
            ]))
    finally:
        for p in added:
            if p in sys.path:
                sys.path.remove(p)
    return sink.result(exit_code=code)


def functions_executed(
    repo_dir: str | os.PathLike[str], trace: TraceResult
) -> set[tuple[str, int]]:
    """把追踪到的执行行号归属回函数，返回 ``{(repo 相对 posix 路径, 函数起始行)}``。

    判定「被调用过」的规则：
    - 该函数范围内出现 ``call`` 事件（``called_lines``）——函数真的被进入了；
    - 或函数体内（``lineno < line <= end_lineno``）出现执行行。

    模块导入时 ``def`` 语句本身会产生一条 ``line`` 事件（行号 == 函数起始行），
    它只说明函数被定义、不能证明被调用，所以不能只凭「范围内有执行行」判定。

    只统计生产 .py 源码（与 ranking 同口径），仓库外路径（pytest 内部、stdlib）忽略。
    """
    root = Path(repo_dir).resolve()

    def _group(pairs: Iterable[tuple[str, int]]) -> dict[Path, set[int]]:
        grouped: dict[Path, set[int]] = {}
        for raw_path, lineno in pairs:
            if not raw_path:
                continue
            path = Path(raw_path)
            if not path.is_absolute():
                path = Path.cwd() / path
            try:
                path = path.resolve()
                path.relative_to(root)
            except (OSError, ValueError):
                continue
            grouped.setdefault(path, set()).add(lineno)
        return grouped

    by_path = _group(trace.executed_lines)
    called_by_path = _group(trace.called_lines)
    touched: set[tuple[str, int]] = set()
    for path, lines in by_path.items():
        rel = path.relative_to(root).as_posix()
        if not is_production_python(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        calls = called_by_path.get(path, set())
        for m in analyze_module(tree, rel):
            has_call = any(m.lineno <= ln <= m.end_lineno for ln in calls)
            has_body_line = any(m.lineno < ln <= m.end_lineno for ln in lines)
            if has_call or has_body_line:
                touched.add((rel, m.lineno))
    return touched


def apply_trace(
    store: EvidenceStore,
    project: str,
    repo_dir: str | os.PathLike[str],
    trace: TraceResult,
    *,
    top_n: int | None = None,
) -> list[CandidateFunction]:
    """把追踪结果写回 ``candidate_function`` 表，并重算 score（闭环）。

    实质是以 ``executed`` 集合重跑 ``ranking.rank()``：
    - 命中的函数 ``executed_at_runtime=True``、拿 1.0 运行时因子
    - 未命中的 ``executed_at_runtime=False``、拿 0.5 降权因子
    """
    executed = functions_executed(repo_dir, trace)
    return rank(store, project, repo_dir, top_n=top_n, executed=executed)


def execution_stats(store: EvidenceStore, project: str) -> dict[str, float | int]:
    """从 ``candidate_function`` 表统计「触达率」，供报告 4.2 节直接引用。"""
    rows = store.conn.execute(
        "SELECT metrics_json FROM candidate_function WHERE project = ?", (project,)
    ).fetchall()
    total = len(rows)
    executed = 0
    for row in rows:
        # 不再吞掉 json.loads 的异常：metrics_json 损坏应当直接暴露，而不是
        # 静默返回 rate=0.0（PR #29 评审意见）。
        payload = json.loads(row["metrics_json"])
        if not isinstance(payload, dict):
            raise ValueError("candidate_function.metrics_json 不是 JSON 对象")
        if payload.get("executed_at_runtime") is True:
            executed += 1
    rate = executed / total if total else 0.0
    return {"total": total, "executed": executed, "rate": round(rate, 4)}
