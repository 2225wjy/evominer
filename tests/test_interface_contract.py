"""冻结接口契约测试：`docs/接口约定.md`（v2）与代码必须同源。

四个模块通过数据类与 `evidence.db` 解耦，接口冻结后任何字段、列名、导出名的
漂移都应先让这里的测试失败，而不是让下游模块在运行时才发现。
只校验文档明文承诺的东西，不锁定内部实现。
"""

import argparse
from dataclasses import FrozenInstanceError, fields, is_dataclass
from datetime import datetime, timezone
from typing import get_args

import pytest

from evominer import contracts, types
from evominer.mining import cli as mining_cli
from evominer.structure import metrics as structure_metrics
from evominer.structure import scoring as structure_scoring
from evominer.store import SCHEMA_VERSION, EvidenceStore

# docs/接口约定.md（v2）§数据类 列出的字段全集
DOCUMENTED_DATACLASS_FIELDS = {
    "CommitFact": {
        "sha", "project", "author", "ts", "message", "is_bugfix", "added", "deleted",
        "files", "is_merge", "parent_count", "bugfix_strong", "bugfix_rules",
    },
    "IssueRecord": {
        "project", "issue_no", "title", "state", "is_bug", "opened_at", "body",
        "labels", "closed_at", "closing_pr", "body_langs",
    },
    "CandidateFunction": {
        "project", "path", "func_name", "lineno", "cyclomatic", "max_depth",
        "has_type_hints", "pattern_hits", "executed_at_runtime", "score",
    },
    "Finding": {
        "run_id", "project", "func_name", "contract_src", "counterexample",
        "verdict", "confidence", "upstream_issue", "created_at",
    },
}

# docs/接口约定.md（v2）§表结构 列出的关键字段
DOCUMENTED_TABLE_COLUMNS = {
    "commit_fact": {
        "project", "sha", "author", "ts", "ts_iso", "message", "is_bugfix",
        "bugfix_strong", "bugfix_rules", "is_merge", "parent_count", "added", "deleted",
    },
    "commit_file": {"project", "sha", "path", "added", "deleted", "renamed_from"},
    "issue": {
        "project", "issue_no", "title", "state", "is_bug", "opened_at", "closed_at",
        "labels", "body", "closing_pr", "body_langs",
    },
    "candidate_function": {"project", "path", "func_name", "lineno", "metrics_json", "score"},
    "finding": {
        "id", "run_id", "project", "func_name", "contract_src", "counterexample",
        "verdict", "confidence", "upstream_issue", "created_at",
    },
    "analysis_run": {
        "run_id", "started_at", "finished_at", "tool_versions", "coverage_pct", "notes",
    },
}


@pytest.mark.parametrize("name", sorted(DOCUMENTED_DATACLASS_FIELDS))
def test_frozen_dataclasses_match_documented_fields(name):
    cls = getattr(types, name)
    assert is_dataclass(cls), f"{name} 必须是数据类"
    assert {f.name for f in fields(cls)} == DOCUMENTED_DATACLASS_FIELDS[name], (
        f"{name} 字段与接口约定不一致；改字段必须先改 docs/接口约定.md"
    )


def test_dataclasses_reject_mutation_and_keep_documented_defaults():
    fact = types.CommitFact(
        sha="a" * 40, project="demo", author="dev <d@e>",
        ts=datetime(2026, 1, 1, tzinfo=timezone.utc), message="msg",
        is_bugfix=False, added=0, deleted=0,
    )
    with pytest.raises(FrozenInstanceError):
        fact.message = "changed"  # type: ignore[misc]
    assert fact.files == () and fact.is_merge is False and fact.parent_count == 1
    assert fact.bugfix_strong is False and fact.bugfix_rules == ()
    assert fact.churn == 0

    issue = types.IssueRecord(
        project="demo", issue_no=1, title="t", state="open", is_bug=False,
        opened_at=fact.ts, body="",
    )
    assert (issue.labels, issue.closed_at, issue.closing_pr, issue.body_langs) == ((), None, None, None)

    finding = types.Finding(
        run_id="r", project="demo", func_name="f",
        contract_src="@require(lambda x: x > 0)", counterexample="f(0)",
        verdict="real_bug", confidence="high",
    )
    assert finding.upstream_issue is None and finding.created_at is not None


def test_verdict_and_confidence_literals_match_docs():
    assert set(get_args(types.Verdict)) == {"real_bug", "bad_contract", "tool_limitation", "duplicate"}
    assert set(get_args(types.Confidence)) == {"high", "medium", "low"}


def test_store_schema_contains_every_documented_column(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as store:
        for table, required in DOCUMENTED_TABLE_COLUMNS.items():
            cols = {r["name"] for r in store.conn.execute(f"PRAGMA table_info({table})")}
            assert required <= cols, f"{table} 缺少接口约定里的列：{sorted(required - cols)}"
        recorded = store.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert int(recorded["value"]) == SCHEMA_VERSION


def test_store_public_methods_from_docs_are_present():
    for name in (
        "close", "commit_facts", "issue_records", "set_issue_body_langs",
        "candidate_functions", "add_finding", "findings", "start_run",
        "finish_run", "hotspots", "counts",
    ):
        assert callable(getattr(EvidenceStore, name)), f"EvidenceStore 缺少接口约定里的 {name}"


def test_contracts_package_exports_are_importable():
    for name in contracts.__all__:
        assert hasattr(contracts, name), f"contracts.__all__ 里的 {name} 实际不存在"
    assert callable(contracts.extract_function_contracts)
    assert callable(contracts.inject_source)
    assert callable(contracts.write_instrumented_copy)
    assert set(contracts.ORIGIN_CONFIDENCE) == {"type_annotation", "assert", "docstring"}
    assert set(contracts.ORIGIN_CONFIDENCE.values()) <= set(get_args(types.Confidence))


def test_structure_packages_export_documented_symbols():
    for name in structure_metrics.__all__:
        assert hasattr(structure_metrics, name)
    for name in structure_scoring.__all__:
        assert hasattr(structure_scoring, name)
    assert callable(structure_metrics.analyze_module)
    assert callable(structure_scoring.score_function)
    assert {f.name for f in fields(structure_scoring.ScoreBreakdown)} == {
        "static", "churn_factor", "runtime_factor", "final",
    }


def test_mining_cli_surface_matches_docs():
    parser = mining_cli.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert set(sub.choices) == {"commits", "issues", "enrich", "metrics", "rules", "run"}
    assert set(mining_cli.PROJECTS) == {"flask", "requests", "jinja"}
    assert {meta["repo"] for meta in mining_cli.PROJECTS.values()} == {
        "pallets/flask", "psf/requests", "pallets/jinja",
    }
