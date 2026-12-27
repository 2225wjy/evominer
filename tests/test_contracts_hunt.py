"""M3 持久化流水线测试：注入、求解、最小化、判定、入库、预算与续跑。"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import icontract
import pytest

from evominer.contracts import (
    Counterexample,
    ExecutionResult,
    HuntError,
    hunt,
)
from evominer.store import EvidenceStore
from evominer.types import CandidateFunction, Finding


def _line_of(source: str, name: str) -> int:
    return next(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )


def _candidate(
    project: str,
    path: str,
    source: str,
    name: str,
    score: float,
    *,
    lineno: int | None = None,
) -> CandidateFunction:
    return CandidateFunction(
        project=project,
        path=path,
        func_name=name,
        lineno=lineno if lineno is not None else _line_of(source, name),
        cyclomatic=2,
        max_depth=1,
        has_type_hints=True,
        pattern_hits=(),
        executed_at_runtime=True,
        score=score,
    )


def _result(target: object, status: str = "no_counterexample", messages: tuple[str, ...] = ()) -> ExecutionResult:
    filename = str(target)
    examples = tuple(
        Counterexample(filename, 1, message, f"{filename}:1: error: {message}")
        for message in messages
    )
    return ExecutionResult(
        status=status,  # type: ignore[arg-type]
        command=("fake-crosshair", filename),
        returncode=1 if messages else (0 if status == "no_counterexample" else None),
        duration_seconds=0.01,
        stdout="\n".join(item.raw for item in examples),
        stderr="DLL load failed while importing _crosshair_tracers" if status == "execution_error" else "",
        counterexamples=examples,
    )


def _pipeline_repo(tmp_path: Path) -> tuple[Path, str]:
    source = (
        "def reciprocal(x: int) -> str:\n"
        "    return 100 // x\n"
        "\n"
        "def positive_only(x):\n"
        '    """x must be positive."""\n'
        "    return x\n"
        "\n"
        "def safe_identity(x: int) -> int:\n"
        "    return x\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text(source, encoding="utf-8")
    return repo, source


def test_hunt_end_to_end_with_real_injection_minimization_verdict_and_store(tmp_path: Path):
    repo, source = _pipeline_repo(tmp_path)
    project = "acme/calc"
    db = tmp_path / "evidence.db"
    output = tmp_path / "contracts_out"
    original_bytes = (repo / "calc.py").read_bytes()

    with EvidenceStore(db) as store:
        store.candidate_functions(
            [
                _candidate(project, "calc.py", source, "safe_identity", 10),
                _candidate(project, "calc.py", source, "reciprocal", 90),
                _candidate(project, "calc.py", source, "positive_only", 50),
            ]
        )
        calls: list[Path] = []

        def fake_runner(target, **kwargs):
            calls.append(Path(target))
            text = Path(target).read_text(encoding="utf-8")
            if "@_evominer_icontract.ensure(lambda result: isinstance(result, str))" in text:
                return _result(
                    target,
                    "counterexample",
                    (
                        "false when calling reciprocal(1) (which returns 100)",
                        "false when calling reciprocal( 1 ) (which returns 100)",
                    ),
                )
            if "@_evominer_icontract.require(lambda x: x > 0)" in text:
                return _result(
                    target,
                    "counterexample",
                    ("precondition violated when calling positive_only(-1)",),
                )
            return _result(target)

        result = hunt(
            store,
            project,
            repo,
            run_id="run-hunt-e2e",
            output_root=output,
            timeout_seconds=4,
            minimization_timeout_seconds=10,
            runner=fake_runner,
        )

        assert [Path(item).name for item in calls] == ["calc.py", "calc.py", "calc.py"]
        assert result.candidates_total == 3
        assert result.evaluated_now == 3
        assert result.skipped_from_checkpoint == 0
        assert result.saved_count == 2
        assert [item.status for item in result.outcomes] == [
            "saved",
            "duplicate",
            "saved",
            "no_counterexample",
        ]
        assert [(item.func_name, item.verdict, item.confidence) for item in result.saved_outcomes] == [
            ("reciprocal", "real_bug", "medium"),
            ("positive_only", "bad_contract", "high"),
        ]
        assert result.outcomes[1].verdict == "duplicate"
        assert result.outcomes[3].status == "no_counterexample"

        stored = store.findings("run-hunt-e2e")
        assert len(stored) == 2
        stored_ids = tuple(
            row["id"]
            for row in store.conn.execute(
                "SELECT id FROM finding WHERE run_id = 'run-hunt-e2e' ORDER BY id"
            )
        )
        assert result.finding_ids == stored_ids
        reciprocal, positive = stored
        assert isinstance(reciprocal, Finding)
        assert (reciprocal.func_name, reciprocal.verdict, reciprocal.confidence) == (
            "reciprocal",
            "real_bug",
            "medium",
        )
        assert reciprocal.contract_src == (
            "@_evominer_icontract.ensure(lambda result: isinstance(result, str))"
        )
        assert reciprocal.counterexample.startswith("# evominer-module-sha256: ")
        assert len(reciprocal.counterexample.splitlines()) == 4
        with pytest.raises(icontract.ViolationError):
            exec(compile(reciprocal.counterexample, "<stored-repro>", "exec"), {})

        assert (positive.func_name, positive.verdict, positive.confidence) == (
            "positive_only",
            "bad_contract",
            "high",
        )
        assert positive.contract_src == "@_evominer_icontract.require(lambda x: x > 0)"
        with pytest.raises(icontract.ViolationError):
            exec(compile(positive.counterexample, "<stored-repro>", "exec"), {})

        run = store.conn.execute(
            "SELECT * FROM analysis_run WHERE run_id = 'run-hunt-e2e'"
        ).fetchone()
        assert run["finished_at"] is not None
        assert "acme/calc" in run["notes"]
        assert "crosshair-tool" in json.loads(run["tool_versions"])
        assert run["notes"] == "M3 contracts hunt: acme/calc"

    assert (repo / "calc.py").read_bytes() == original_bytes
    assert Path(result.checkpoint_path).is_file()
    payload = json.loads(Path(result.checkpoint_path).read_text(encoding="utf-8"))
    assert len(payload["processed"]) == 3
    assert len(payload["outcomes"]) == 4

    # 同一 run_id 重跑：检查点跳过所有候选，不触达 runner，也不重复写 finding。
    with EvidenceStore(db) as reopened:
        def forbidden_runner(*args, **kwargs):
            raise AssertionError("断点续跑不应再次运行已处理候选")

        resumed = hunt(
            reopened,
            project,
            repo,
            run_id="run-hunt-e2e",
            output_root=output,
            runner=forbidden_runner,
        )
        assert resumed.evaluated_now == 0
        assert resumed.skipped_from_checkpoint == 3
        assert resumed.saved_count == 2
        assert len(reopened.findings()) == 2

        # 换 run_id 仍会重新求解，但数据库已有相同最小复现时全部标为 duplicate。
        calls.clear()
        again = hunt(
            reopened,
            project,
            repo,
            run_id="run-hunt-again",
            output_root=output,
            runner=fake_runner,
            minimization_timeout_seconds=10,
        )
        assert len(calls) == 3
        assert again.saved_count == 0
        assert [item.status for item in again.outcomes] == [
            "duplicate",
            "duplicate",
            "duplicate",
            "no_counterexample",
        ]
        assert len(reopened.findings()) == 2
        assert reopened.findings("run-hunt-again") == []


def test_budget_checkpoint_resume_and_fresh_overwrite(tmp_path: Path):
    source = (
        "def first(x: int) -> int:\n    return x\n"
        "def second(x: int) -> int:\n    return x\n"
        "def third(x: int) -> int:\n    return x\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(source, encoding="utf-8")
    project = "acme/budget"
    output = tmp_path / "contracts_out"
    calls: list[str] = []

    def clean_runner(target, **kwargs):
        calls.append(Path(target).name)
        return _result(target)

    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [
                _candidate(project, "mod.py", source, "first", 30),
                _candidate(project, "mod.py", source, "second", 20),
                _candidate(project, "mod.py", source, "third", 10),
            ]
        )
        first = hunt(
            store,
            project,
            repo,
            run_id="budget-run",
            budget=2,
            output_root=output,
            runner=clean_runner,
        )
        assert first.evaluated_now == 2 and first.skipped_from_checkpoint == 0
        assert [item.func_name for item in first.outcomes] == ["first", "second"]
        assert len(calls) == 2

        second = hunt(
            store,
            project,
            repo,
            run_id="budget-run",
            budget=2,
            output_root=output,
            runner=clean_runner,
        )
        assert second.evaluated_now == 1 and second.skipped_from_checkpoint == 2
        assert [item.func_name for item in second.outcomes] == ["first", "second", "third"]
        assert len(calls) == 3

        done = hunt(
            store,
            project,
            repo,
            run_id="budget-run",
            budget=0,
            output_root=output,
            runner=clean_runner,
        )
        assert done.evaluated_now == 0 and done.skipped_from_checkpoint == 3
        assert len(calls) == 3

        fresh = hunt(
            store,
            project,
            repo,
            run_id="budget-run",
            budget=0,
            output_root=output,
            resume=False,
            runner=clean_runner,
        )
        assert fresh.evaluated_now == 0 and fresh.skipped_from_checkpoint == 0
        assert fresh.outcomes == ()
        payload = json.loads(fresh.checkpoint_path.read_text(encoding="utf-8"))
        assert payload["processed"] == [] and payload["outcomes"] == []


@pytest.mark.parametrize(
    ("status", "expected_status", "expected_verdict"),
    [
        ("timeout", "tool_limitation", "tool_limitation"),
        ("tool_limitation", "tool_limitation", "tool_limitation"),
        ("execution_error", "execution_error", None),
    ],
)
def test_tool_and_environment_failures_are_checkpointed_but_not_persisted(
    tmp_path: Path, status: str, expected_status: str, expected_verdict: str | None
):
    source = "def risky(x: int) -> int:\n    return x\n"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(source, encoding="utf-8")
    project = "acme/tool"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions([_candidate(project, "mod.py", source, "risky", 5)])
        result = hunt(
            store,
            project,
            repo,
            run_id=f"run-{status}",
            output_root=tmp_path / "out",
            runner=lambda target, **kwargs: _result(target, status=status),
        )
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.status == expected_status
        assert outcome.verdict == expected_verdict
        assert outcome.confidence == ("high" if expected_verdict else None)
        assert result.saved_count == 0
        assert store.findings() == []


def test_no_contract_missing_source_traversal_and_minimization_error_are_reported(tmp_path: Path):
    source = "def plain(x=1):\n    return x\n"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(source, encoding="utf-8")
    project = "acme/errors"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [
                _candidate(project, "mod.py", source, "plain", 30),
                _candidate(project, "missing.py", "def gone():\n    pass\n", "gone", 20, lineno=1),
                _candidate(project, "../outside.py", "def escape():\n    pass\n", "escape", 10, lineno=1),
            ]
        )

        def should_not_run(*args, **kwargs):
            raise AssertionError("无契约、缺失源文件和越界路径都不应启动 crosshair")

        result = hunt(
            store,
            project,
            repo,
            run_id="errors-run",
            output_root=tmp_path / "out",
            runner=should_not_run,
        )
        assert [item.status for item in result.outcomes] == [
            "no_contracts",
            "source_error",
            "source_error",
        ]
        assert "仓库内相对路径" in result.outcomes[2].detail


def test_unparseable_counterexample_is_not_persisted(tmp_path: Path):
    source = "def f(x: int) -> str:\n    return x\n"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(source, encoding="utf-8")
    project = "acme/minfail"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions([_candidate(project, "mod.py", source, "f", 1)])
        result = hunt(
            store,
            project,
            repo,
            run_id="minfail",
            output_root=tmp_path / "out",
            runner=lambda target, **kwargs: _result(
                target, "counterexample", ("false result without invocation",)
            ),
        )
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.status == "minimization_error"
        assert outcome.verdict == "real_bug" and outcome.finding_id is None
        assert "when calling" in outcome.detail
        assert store.findings() == []


def test_argument_validation_and_malformed_candidate_row(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    with EvidenceStore(tmp_path / "q.db") as store:
        with pytest.raises(ValueError, match="budget"):
            hunt(store, "p", repo, budget=-1)
        with pytest.raises(ValueError, match="budget"):
            hunt(store, "p", repo, budget=True)
        with pytest.raises(ValueError, match="project"):
            hunt(store, "   ", repo)
        with pytest.raises(ValueError, match="run_id"):
            hunt(store, "p", repo, run_id="  ")
        with pytest.raises(HuntError, match="repo_dir"):
            hunt(store, "p", tmp_path / "missing")

        store.conn.execute(
            "INSERT INTO candidate_function VALUES (?, ?, ?, ?, ?, ?)",
            ("p", "mod.py", "bad", 1, "{not-json", 1.0),
        )
        store.conn.commit()
        with pytest.raises(HuntError, match="candidate_function"):
            hunt(store, "p", repo, output_root=tmp_path / "out")


def test_unexpected_runner_exception_is_isolated_to_one_candidate(tmp_path: Path):
    source = (
        "def first(x: int) -> int:\n    return x\n"
        "def second(x: int) -> int:\n    return x\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(source, encoding="utf-8")
    project = "acme/flaky-runner"
    calls: list[str] = []

    def flaky_runner(target, **kwargs):
        calls.append(str(target))
        if len(calls) == 1:
            raise RuntimeError("runner adapter crashed")
        return _result(target)

    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [
                _candidate(project, "mod.py", source, "first", 20),
                _candidate(project, "mod.py", source, "second", 10),
            ]
        )
        result = hunt(
            store,
            project,
            repo,
            run_id="flaky-runner",
            output_root=tmp_path / "out",
            runner=flaky_runner,
        )
        assert len(calls) == 2, "第一个候选异常后仍应继续处理第二个候选"
        assert [(item.func_name, item.status) for item in result.outcomes] == [
            ("first", "execution_error"),
            ("second", "no_counterexample"),
        ]
        assert "crosshair runner 未预期异常：RuntimeError: runner adapter crashed" in result.outcomes[0].detail
        payload = json.loads(result.checkpoint_path.read_text(encoding="utf-8"))
        assert len(payload["processed"]) == 2
        assert store.findings() == []


def test_unexpected_minimizer_exception_becomes_execution_error_outcome(tmp_path: Path):
    repo, source = _pipeline_repo(tmp_path)
    project = "acme/flaky-minimizer"

    def flaky_minimizer(*args, **kwargs):
        raise RuntimeError("minimizer adapter crashed")

    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [_candidate(project, "calc.py", source, "reciprocal", 90)]
        )
        result = hunt(
            store,
            project,
            repo,
            run_id="flaky-minimizer",
            output_root=tmp_path / "out",
            runner=lambda target, **kwargs: _result(
                target,
                "counterexample",
                ("false when calling reciprocal(1) (which returns 100)",),
            ),
            minimizer=flaky_minimizer,
        )
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.status == "execution_error"
        assert outcome.verdict is None and outcome.finding_id is None
        assert "反例最小化器未预期异常：RuntimeError: minimizer adapter crashed" in outcome.detail
        assert result.saved_count == 0
        assert store.findings() == []
        payload = json.loads(result.checkpoint_path.read_text(encoding="utf-8"))
        assert len(payload["processed"]) == 1


def test_hunt_passes_source_evidence_and_does_not_persist_validation_raise_as_real_bug(
    tmp_path: Path,
):
    source = (
        "class InvalidValue(Exception):\n"
        "    pass\n\n"
        "def validate_positive(x: int) -> None:\n"
        "    '拒绝非正数。'\n"
        "    if x <= 0:\n"
        "        raise InvalidValue('must be positive')\n"
        "    return None\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "validate.py").write_text(source, encoding="utf-8")
    project = "acme/validation"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [
                _candidate(
                    project,
                    "validate.py",
                    source,
                    "validate_positive",
                    10,
                )
            ]
        )
        result = hunt(
            store,
            project,
            repo,
            run_id="validation-run",
            output_root=tmp_path / "out",
            runner=lambda target, **kwargs: _result(
                target,
                "counterexample",
                ("InvalidValue: must be positive when calling validate_positive(0)",),
            ),
            minimization_timeout_seconds=15,
        )
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.status == "saved"
        assert (outcome.verdict, outcome.confidence) == ("bad_contract", "high")
        assert "显式 raise InvalidValue" in outcome.detail
        [finding] = store.findings("validation-run")
        assert (finding.verdict, finding.confidence) == ("bad_contract", "high")
        assert finding.func_name == "validate_positive"
        assert finding.contract_src == "@_evominer_icontract.ensure(lambda result: result is None)"
        assert len(finding.counterexample.splitlines()) == 4


def test_real_crosshair_hunt_smoke(tmp_path: Path):
    """真实求解全链路；本机原生扩展被策略拦截时按明确原因跳过，Linux CI 执行。"""
    source = "def reciprocal(x: int) -> str:\n    return 100 // x\n"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text(source, encoding="utf-8")
    project = "acme/real-hunt"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions([_candidate(project, "calc.py", source, "reciprocal", 1)])
        result = hunt(
            store,
            project,
            repo,
            run_id="real-hunt",
            output_root=tmp_path / "out",
            timeout_seconds=45.0,
            per_condition_timeout=8.0,
            minimization_timeout_seconds=15.0,
        )
        if result.outcomes and result.outcomes[0].status == "execution_error":
            detail = result.outcomes[0].detail.casefold()
            if any(marker in detail for marker in ("dll load failed", "libz3.dll", "no module named crosshair")):
                pytest.skip("本机应用程序控制策略阻止 crosshair/z3 原生扩展；由 Linux CI 验证真实全链路")

        assert result.saved_count >= 1, result.outcomes
        findings = store.findings("real-hunt")
        assert findings
        assert all(item.verdict == "real_bug" for item in findings)
        with pytest.raises((icontract.ViolationError, ZeroDivisionError)):
            exec(compile(findings[0].counterexample, "<real-hunt-repro>", "exec"), {})
