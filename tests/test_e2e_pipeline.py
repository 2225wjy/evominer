"""离线端到端集成测试：小样本仓库跑通 M1 → M2 → M3 → M4 全流水线。

不联网、不依赖 `data/evidence.db`：在 tmp_path 里造一个带缺陷样本的小 git 仓库，
从 `python -m evominer.mining commits` 采集开始，依次经过 M2 静态指标与打分、
M3 契约提取 + libcst 注入 + 执行反例，最后把 finding 与覆盖率写入存证库并重开校验。
任何一段的接口对不上，这里会先红。
"""

from __future__ import annotations

import ast
import json
import os
import runpy
import subprocess
from pathlib import Path

import icontract
import pytest

from evominer.contracts import (
    DEFAULT_ALIAS,
    ORIGIN_CONFIDENCE,
    extract_function_contracts,
    write_instrumented_copy,
)
from evominer.mining import metrics
from evominer.mining.cli import main
from evominer.store import EvidenceStore
from evominer.structure.metrics import analyze_module
from evominer.structure.scoring import score_function
from evominer.types import CandidateFunction, Finding

PROJECT = "acme/calc"

CALC_V1 = '''\
"""Tiny sample module used by the offline end-to-end pipeline test."""


def clamp_positive(x: int) -> int:
    """Return x unchanged."""
    return x


def ratio(total: int, count: int):
    """Divide total by count, returning 0.0 for an empty bucket."""
    return total / count


def normalize(values: list) -> int:
    """Return a normalized weight for the bucket.

    values must be non-empty
    """
    return 100 // len(values)
'''

CALC_V2 = CALC_V1.replace(
    '''def clamp_positive(x: int) -> int:
    """Return x unchanged."""
    return x''',
    '''def clamp_positive(x: int) -> int:
    """Return x unchanged.

    x must be positive
    """
    assert x > 0
    return x''',
).replace(
    '''def ratio(total: int, count: int):
    """Divide total by count, returning 0.0 for an empty bucket."""
    return total / count''',
    '''def ratio(total: int, count: int):
    """Divide total by count, returning 0.0 for an empty bucket."""
    if count == 0:
        return 0.0
    return total / count''',
)


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> None:
    proc = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True,
                          text=True, env={**os.environ, **(env or {})})
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """三个提交：初始版本、一次真修复、一次被排除的文档 typo。"""
    repo = tmp_path / "sample"
    (repo / "pkg").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "dev")
    _git(repo, "config", "user.email", "dev@example.com")

    def commit(message: str, date: str) -> None:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", message,
             env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})

    (repo / "README.md").write_text("# calc demo\n", encoding="utf-8")
    (repo / "pkg" / "calc.py").write_text(CALC_V1, encoding="utf-8")
    commit("Add calculator module", "2026-01-05T12:00:00+00:00")

    (repo / "pkg" / "calc.py").write_text(CALC_V2, encoding="utf-8")
    commit("Fix crash on empty input", "2026-02-05T12:00:00+00:00")

    (repo / "README.md").write_text("# calc demo\n\nUsage docs.\n", encoding="utf-8")
    commit("Fix typo in docs", "2026-03-05T12:00:00+00:00")
    return repo


def test_offline_pipeline_from_git_history_to_finding(sample_repo, tmp_path):
    db = str(tmp_path / "evidence.db")

    # ---------- M1：git 历史 → commit_fact / commit_file → 演化指标 ----------
    assert main(["--db", db, "--run-id", "run-e2e-m1", "commits",
                 "--project", PROJECT, "--repo", str(sample_repo)]) == 0

    with EvidenceStore(db) as store:
        stats = metrics.bugfix_stats(store, PROJECT)
        assert (stats.total, stats.non_merge, stats.merges) == (3, 3, 0)
        assert (stats.bugfix, stats.strict, stats.weak_only) == (1, 1, 0), (
            "只有 Fix crash 算缺陷修复；Fix typo in docs 必须被排除项过滤"
        )
        table = metrics.hotspot_table(store, PROJECT)
        assert [row["path"] for row in table] == ["pkg/calc.py"], "code_only 口径应排除 README.md"
        assert table[0]["churn"] == dict(store.hotspots(PROJECT))["pkg/calc.py"]
        assert table[0]["bugfix_commits"] == 1

        # ---------- M2：静态指标 → score → CandidateFunction 落库 ----------
        calc_path = sample_repo / "pkg" / "calc.py"
        source = calc_path.read_text(encoding="utf-8")
        analyzed = analyze_module(ast.parse(source), "pkg/calc.py")
        assert [m.func_name for m in analyzed] == ["clamp_positive", "ratio", "normalize"]

        # 动态确认候选函数真的会被执行到（pysnooper 追踪接入后由 M2 工具替代手工调用）
        original = runpy.run_path(str(calc_path))
        assert original["clamp_positive"](2) == 2
        assert original["ratio"](3, 2) == 1.5
        with pytest.raises(ZeroDivisionError):
            original["normalize"]([])

        churn = dict(store.hotspots(PROJECT)).get("pkg/calc.py", 0)
        rows = []
        for m in analyzed:
            breakdown = score_function(m, churn=churn, executed_at_runtime=True)
            rows.append(CandidateFunction(
                project=PROJECT, path="pkg/calc.py", func_name=m.func_name, lineno=m.lineno,
                cyclomatic=m.cyclomatic, max_depth=m.max_depth, has_type_hints=m.has_type_hints,
                pattern_hits=(), executed_at_runtime=True, score=breakdown.final,
            ))
        assert store.candidate_functions(rows) == 3

        ranked = [dict(r) for r in store.conn.execute(
            "SELECT func_name, score, metrics_json FROM candidate_function "
            "WHERE project = ? ORDER BY score DESC", (PROJECT,),
        )]
        scores = {r["func_name"]: r["score"] for r in ranked}
        # ratio 有分支且缺返回值注解，静态风险最高，M3 应最先查它
        assert ranked[0]["func_name"] == "ratio"
        assert scores["ratio"] > scores["clamp_positive"] == scores["normalize"]
        payload = json.loads(ranked[0]["metrics_json"])
        assert payload["cyclomatic"] == 2 and payload["has_type_hints"] is False

        # ---------- M3：契约提取 → libcst 注入副本 → 执行得到反例 ----------
        by_name = {block.func_name: block for block in extract_function_contracts(source)}
        assert set(by_name) == {"clamp_positive", "ratio", "normalize"}

        clamp_block = by_name["clamp_positive"]
        assert {c.origin for c in clamp_block.contracts} == {"type_annotation", "assert"}
        assert any(c.predicate == "lambda x: x > 0" and c.confidence == "medium"
                   for c in clamp_block.contracts)

        normalize_block = by_name["normalize"]
        assert {c.origin for c in normalize_block.contracts} == {"type_annotation", "docstring"}
        empty_guard = next(c for c in normalize_block.contracts if c.origin == "docstring")
        assert empty_guard.predicate == "lambda values: len(values) > 0"
        assert empty_guard.confidence == ORIGIN_CONFIDENCE["docstring"] == "low"

        original_bytes = calc_path.read_bytes()
        instrumented = write_instrumented_copy(
            calc_path, tmp_path / "contracts_out" / "calc.py", extract_function_contracts(source))
        assert instrumented == tmp_path / "contracts_out" / "calc.py"
        assert calc_path.read_bytes() == original_bytes, "契约注入绝不能改原仓库文件"
        assert "import icontract as _evominer_icontract" in instrumented.read_text(encoding="utf-8")

        ns = runpy.run_path(str(instrumented))
        assert ns["clamp_positive"](2) == 2
        assert ns["ratio"](3, 2) == 1.5
        assert ns["normalize"]([1, 2, 3, 4]) == 25
        # 文档串推导出的低置信度前置条件，拦住了原函数会 ZeroDivisionError 的输入
        with pytest.raises(icontract.ViolationError):
            ns["normalize"]([])
        # 类型注解推导出的高置信度前置条件，拦住类型不符的调用
        with pytest.raises(icontract.ViolationError):
            ns["ratio"]("3", 2)
        # 由入口 assert 提升的中置信度前置条件
        with pytest.raises(icontract.ViolationError):
            ns["clamp_positive"](0)

        # ---------- M4：finding 与运行溯源写回存证库 ----------
        run_id = "run-e2e-offline"
        store.start_run(run_id, tool_versions={"python": "3.11", "icontract": icontract.__version__},
                        notes="offline e2e pipeline")
        finding_id = store.add_finding(Finding(
            run_id=run_id, project=PROJECT, func_name="normalize",
            contract_src=empty_guard.render_decorator(DEFAULT_ALIAS),
            counterexample="normalize([])",
            verdict="real_bug", confidence=empty_guard.confidence,
        ))
        assert finding_id > 0
        store.finish_run(run_id, coverage_pct=89.0)

    # ---------- 重开数据库：所有模块写入的事实都还在且形状正确 ----------
    with EvidenceStore(db) as reopened:
        assert reopened.counts(PROJECT)["commits"] == 3
        got = reopened.findings(run_id)
        assert len(got) == 1
        assert (got[0].func_name, got[0].verdict, got[0].confidence) == ("normalize", "real_bug", "low")
        assert got[0].contract_src == "@_evominer_icontract.require(lambda values: len(values) > 0)"
        assert got[0].counterexample == "normalize([])"

        run_row = reopened.conn.execute(
            "SELECT * FROM analysis_run WHERE run_id = ?", (run_id,)).fetchone()
        assert run_row["finished_at"] is not None
        assert run_row["coverage_pct"] == 89.0
        assert "offline e2e" in run_row["notes"]

        m1_run = reopened.conn.execute(
            "SELECT * FROM analysis_run WHERE run_id = 'run-e2e-m1'").fetchone()
        assert m1_run["finished_at"] is not None, "M1 CLI 的批次记录必须与 finding 同库可追溯"
