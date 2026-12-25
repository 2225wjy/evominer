"""M4 分析能力度量（evominer/quality/reach.py）测试：触达率、来源回退与边界。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evominer.contracts import Counterexample, ExecutionResult, hunt
from evominer.quality import ReachError, ReachReport, measure_reach
from evominer.store import EvidenceStore
from evominer.structure.ranking import rank
from evominer.types import CandidateFunction, Finding

PROJECT = "acme/demo"

DEMO_SOURCE = (
    "def clamp_positive(x: int) -> int:\n"
    '    """Return x unchanged."""\n'
    "    return x\n"
    "\n"
    "\n"
    "def reciprocal(x: int) -> str:\n"
    "    return 100 // x\n"
    "\n"
    "\n"
    "def untyped(x):\n"
    "    return x + 1\n"
)

ALL_STATEMENTS = {1, 3, 6, 7, 10, 11}
CLAMP_STATEMENTS = {1, 3}
RECIPROCAL_STATEMENTS = {6, 7}
UNTYPED_STATEMENTS = {10, 11}


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "demo.py").write_text(DEMO_SOURCE, encoding="utf-8")
    return repo


def _result(target, status="no_counterexample", messages=()):
    filename = str(target)
    examples = tuple(
        Counterexample(filename, 1, message, f"{filename}:1: error: {message}")
        for message in messages
    )
    return ExecutionResult(
        status=status,
        command=("fake-crosshair", filename),
        returncode=1 if messages else (0 if status == "no_counterexample" else None),
        duration_seconds=0.01,
        stdout="\n".join(item.raw for item in examples),
        stderr="",
        counterexamples=examples,
    )


def _candidate(project: str, path: str, func_name: str, lineno: int = 1) -> CandidateFunction:
    return CandidateFunction(
        project=project,
        path=path,
        func_name=func_name,
        lineno=lineno,
        cyclomatic=1,
        max_depth=0,
        has_type_hints=True,
        pattern_hits=(),
        executed_at_runtime=False,
        score=1.0,
    )


def test_measure_reach_uses_hunt_checkpoint_and_groups_by_run_id(tmp_path: Path):
    repo = _make_repo(tmp_path)
    out = tmp_path / "contracts_out"

    def mixed_runner(target, **kwargs):
        text = Path(target).read_text(encoding="utf-8")
        if "@_evominer_icontract.ensure(lambda result: isinstance(result, str))" in text:
            return _result(
                target,
                "counterexample",
                ("false when calling reciprocal(1) (which returns 100)",),
            )
        return _result(target)

    def clean_runner(target, **kwargs):
        return _result(target)

    with EvidenceStore(tmp_path / "reach.db") as store:
        ranked = rank(store, PROJECT, repo)
        assert {item.func_name for item in ranked} == {
            "clamp_positive", "reciprocal", "untyped",
        }

        first = hunt(
            store,
            PROJECT,
            repo,
            run_id="run-demo",
            output_root=out,
            runner=mixed_runner,
            minimization_timeout_seconds=10,
        )
        assert {item.func_name: item.status for item in first.outcomes} == {
            "reciprocal": "saved",
            "clamp_positive": "no_counterexample",
            "untyped": "no_contracts",
        }

        report = measure_reach(
            store, PROJECT, run_id="run-demo", repo_dir=repo, output_root=out
        )
        assert isinstance(report, ReachReport)
        assert report.source == "checkpoint"
        assert report.project == PROJECT and report.run_id == "run-demo"
        assert report.candidates == 3
        assert report.reached_functions == 2
        assert report.function_reach == pytest.approx(2 / 3)
        assert report.candidate_files == 1
        assert report.total_lines == len(ALL_STATEMENTS)
        assert report.reached_lines == len(CLAMP_STATEMENTS | RECIPROCAL_STATEMENTS)
        assert report.line_reach == pytest.approx(4 / 6)
        assert report.outcome_counts == {
            "saved": 1,
            "no_counterexample": 1,
            "no_contracts": 1,
        }

        # 第二次 run：没有任何反例，仅靠检查点仍可独立统计该 run 的触达。
        second = hunt(
            store,
            PROJECT,
            repo,
            run_id="run-clean",
            output_root=out,
            runner=clean_runner,
        )
        assert second.saved_count == 0
        clean_report = measure_reach(
            store, PROJECT, run_id="run-clean", repo_dir=repo, output_root=out
        )
        assert clean_report.reached_functions == 2
        assert clean_report.reached_lines == 4
        assert clean_report.outcome_counts == {"no_counterexample": 2, "no_contracts": 1}

        # 不指定 run_id 时合并该项目下全部检查点。
        merged = measure_reach(store, PROJECT, repo_dir=repo, output_root=out)
        assert merged.source == "checkpoint" and merged.run_id is None
        assert merged.reached_functions == 2
        assert merged.outcome_counts == {
            "saved": 1,
            "no_counterexample": 3,
            "no_contracts": 2,
        }


def test_findings_fallback_when_checkpoint_absent(tmp_path: Path):
    repo = _make_repo(tmp_path)
    out = tmp_path / "no_contracts_out"
    with EvidenceStore(tmp_path / "findings.db") as store:
        rank(store, PROJECT, repo)
        store.add_finding(
            Finding(
                run_id="run-finding",
                project=PROJECT,
                func_name="reciprocal",
                contract_src="@_evominer_icontract.ensure(lambda result: isinstance(result, str))",
                counterexample="# evominer-module-sha256: " + "0" * 64 + "\n",
                verdict="real_bug",
                confidence="medium",
            )
        )
        report = measure_reach(store, PROJECT, repo_dir=repo, output_root=out)
        assert report.source == "findings"
        assert report.reached_functions == 1
        assert report.function_reach == pytest.approx(1 / 3)
        assert report.reached_lines == len(RECIPROCAL_STATEMENTS)
        assert report.line_reach == pytest.approx(2 / 6)
        assert report.outcome_counts == {"finding": 1}

        filtered = measure_reach(
            store, PROJECT, run_id="run-finding", repo_dir=repo, output_root=out
        )
        assert filtered.source == "findings" and filtered.reached_functions == 1
        other = measure_reach(
            store, PROJECT, run_id="run-other", repo_dir=repo, output_root=out
        )
        assert other.source == "findings"
        assert other.reached_functions == 0 and other.function_reach == 0.0
        assert other.reached_lines == 0 and other.line_reach == 0.0
        assert other.outcome_counts == {}


def test_zero_denominators_and_empty_findings(tmp_path: Path):
    with EvidenceStore(tmp_path / "empty.db") as store:
        empty = measure_reach(store, "acme/empty", repo_dir=tmp_path / "missing-repo")
        assert empty.source == "findings"
        assert (empty.candidates, empty.reached_functions, empty.function_reach) == (0, 0, 0.0)
        assert (
            empty.candidate_files,
            empty.total_lines,
            empty.reached_lines,
            empty.line_reach,
        ) == (0, 0, 0, 0.0)
        assert empty.outcome_counts == {}

        repo = _make_repo(tmp_path)
        rank(store, PROJECT, repo)
        no_findings = measure_reach(store, PROJECT, repo_dir=repo, output_root=tmp_path / "out")
        assert no_findings.candidates == 3 and no_findings.total_lines == 6
        assert no_findings.reached_functions == 0 and no_findings.reached_lines == 0
        assert no_findings.function_reach == 0.0 and no_findings.line_reach == 0.0
        assert no_findings.source == "findings" and no_findings.outcome_counts == {}


def test_checkpoint_status_classification_and_malformed_checkpoint(tmp_path: Path):
    repo = _make_repo(tmp_path)
    out = tmp_path / "contracts_out"
    ckpt_dir = out / "acme__demo"
    ckpt_dir.mkdir(parents=True)
    payload = {
        "schema": 1,
        "run_id": "run-raw",
        "project": PROJECT,
        "processed": [],
        "outcomes": [
            {"path": "demo.py", "func_name": "reciprocal", "lineno": 6, "status": "execution_error"},
            {"path": "demo.py", "func_name": "clamp_positive", "lineno": 1, "status": "source_error"},
            {"path": "demo.py", "func_name": "untyped", "lineno": 10, "status": "minimization_error"},
        ],
    }
    (ckpt_dir / "hunt-run-raw.json").write_text(json.dumps(payload), encoding="utf-8")

    with EvidenceStore(tmp_path / "ckpt.db") as store:
        rank(store, PROJECT, repo)
        report = measure_reach(
            store, PROJECT, run_id="run-raw", repo_dir=repo, output_root=out
        )
        assert report.source == "checkpoint"
        assert report.reached_functions == 1
        assert report.reached_lines == len(UNTYPED_STATEMENTS)
        assert report.line_reach == pytest.approx(2 / 6)
        assert report.outcome_counts == {
            "execution_error": 1,
            "source_error": 1,
            "minimization_error": 1,
        }

        bad_dir = tmp_path / "bad_out" / "acme__demo"
        bad_dir.mkdir(parents=True)
        (bad_dir / "hunt-bad.json").write_text("{not-json", encoding="utf-8")
        with pytest.raises(ReachError, match="检查点"):
            measure_reach(
                store, PROJECT, run_id="bad", repo_dir=repo, output_root=tmp_path / "bad_out"
            )
        (bad_dir / "hunt-shape.json").write_text(
            json.dumps({"outcomes": [{"path": "demo.py"}]}), encoding="utf-8"
        )
        with pytest.raises(ReachError, match="outcome"):
            measure_reach(
                store, PROJECT, run_id="shape", repo_dir=repo, output_root=tmp_path / "bad_out"
            )


def test_missing_source_bad_paths_and_argument_validation(tmp_path: Path):
    repo = _make_repo(tmp_path)
    out = tmp_path / "out"
    with EvidenceStore(tmp_path / "edge.db") as store:
        with pytest.raises(ValueError, match="project"):
            measure_reach(store, "   ")

        store.candidate_functions([_candidate(PROJECT, "gone.py", "gone")])
        missing = measure_reach(store, PROJECT, repo_dir=repo, output_root=out)
        assert missing.candidates == 1 and missing.candidate_files == 1
        assert missing.total_lines == 0 and missing.reached_lines == 0
        assert missing.line_reach == 0.0
        with pytest.raises(FileNotFoundError, match="repo_dir"):
            measure_reach(store, PROJECT, repo_dir=tmp_path / "missing-repo", output_root=out)

        store.candidate_functions([_candidate("acme/bad", "../escape.py", "escape")])
        with pytest.raises(ReachError, match="相对路径"):
            measure_reach(store, "acme/bad", repo_dir=repo, output_root=out)


def test_line_reach_scopes_line_numbers_per_file(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text(
        "def f(x: int) -> int:\n"
        "    y = x + 1\n"
        "    y += 1\n"
        "    return y\n",
        encoding="utf-8",
    )
    (repo / "b.py").write_text(
        "def g(x: int) -> int:\n"
        "    y = x + 1\n"
        "    y += 1\n"
        "    return y\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    with EvidenceStore(tmp_path / "multi.db") as store:
        store.candidate_functions(
            [
                _candidate(PROJECT, "a.py", "f", 1),
                _candidate(PROJECT, "b.py", "g", 1),
            ]
        )
        store.add_finding(
            Finding(
                run_id="run-a",
                project=PROJECT,
                func_name="f",
                contract_src="@_evominer_icontract.ensure(lambda result: result >= 0)",
                counterexample="# evominer-module-sha256: " + "0" * 64 + "\n",
                verdict="real_bug",
                confidence="medium",
            )
        )
        # 两个文件行号区间完全重叠（1..4），但只有 a.py:f 触达：分母 8、分子 4。
        partial = measure_reach(store, PROJECT, repo_dir=repo, output_root=out)
        assert (partial.total_lines, partial.reached_lines) == (8, 4)
        assert partial.line_reach == pytest.approx(0.5)
        assert partial.reached_functions == 1 and partial.function_reach == pytest.approx(0.5)

        store.add_finding(
            Finding(
                run_id="run-b",
                project=PROJECT,
                func_name="g",
                contract_src="@_evominer_icontract.ensure(lambda result: result >= 0)",
                counterexample="# evominer-module-sha256: " + "0" * 64 + "\n",
                verdict="real_bug",
                confidence="medium",
            )
        )
        # 按 run_id 过滤仍只计 run-a 的触达；不过滤时两个文件都触达，并集为 8。
        filtered = measure_reach(
            store, PROJECT, run_id="run-a", repo_dir=repo, output_root=out
        )
        assert (filtered.total_lines, filtered.reached_lines) == (8, 4)
        assert filtered.line_reach == pytest.approx(0.5)
        merged = measure_reach(store, PROJECT, repo_dir=repo, output_root=out)
        assert (merged.total_lines, merged.reached_lines) == (8, 8)
        assert merged.line_reach == pytest.approx(1.0)
