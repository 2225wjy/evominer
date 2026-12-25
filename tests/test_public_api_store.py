"""EvidenceStore 公共接口契约测试。

`test_store.py` 主要覆盖 M1 的写入路径；本文件补齐 `docs/接口约定.md` 里
M2/M3/M4 依赖、但此前没有任何测试触达的公共方法：`candidate_functions`、
`set_issue_body_langs`、`start_run` / `finish_run` 与 `findings(run_id)` 过滤，
并验证写读往返后的数据形状与时间归一化口径。
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from evominer.store import EvidenceStore
from evominer.types import CandidateFunction, CommitFact, IssueRecord, Finding


def _candidate(**kw):
    base = dict(
        project="demo", path="pkg/calc.py", func_name="ratio", lineno=12,
        cyclomatic=3, max_depth=2, has_type_hints=False,
        pattern_hits=("bare-except",), executed_at_runtime=True, score=42.5,
    )
    base.update(kw)
    return CandidateFunction(**base)


def _finding(run_id="r1", **kw):
    base = dict(
        run_id=run_id, project="demo", func_name="normalize",
        contract_src="@_evominer_icontract.require(lambda values: len(values) > 0)",
        counterexample="normalize([])", verdict="real_bug", confidence="low",
    )
    base.update(kw)
    return Finding(**base)


@pytest.fixture
def store(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as s:
        yield s


def test_candidate_functions_round_trip_and_upsert(store):
    assert store.candidate_functions([]) == 0
    assert store.candidate_functions([_candidate()]) == 1
    row = store.conn.execute("SELECT path, func_name, lineno, metrics_json, score FROM candidate_function").fetchone()
    assert (row["path"], row["func_name"], row["lineno"], row["score"]) == ("pkg/calc.py", "ratio", 12, 42.5)
    # metrics_json 是 M2 写入、M3/报告读取的契约：字段名与类型必须原样往返
    assert json.loads(row["metrics_json"]) == {
        "cyclomatic": 3, "max_depth": 2, "has_type_hints": False,
        "pattern_hits": ["bare-except"], "executed_at_runtime": True,
    }
    # 同一 (project, path, func_name, lineno) 再写入是 upsert：更新分数而不是多出一行
    assert store.candidate_functions([_candidate(score=99.0)]) == 1
    rows = store.conn.execute("SELECT score FROM candidate_function").fetchall()
    assert [r["score"] for r in rows] == [99.0]


def test_candidate_functions_disambiguates_same_name_by_line_and_ranks_by_score(store):
    store.candidate_functions([
        _candidate(func_name="parse", lineno=10, score=1.5),
        _candidate(func_name="parse", lineno=40, score=88.0),
        _candidate(func_name="emit", lineno=5, score=20.0),
    ])
    ranked = store.conn.execute(
        "SELECT func_name, lineno FROM candidate_function WHERE project = 'demo' "
        "ORDER BY score DESC"
    ).fetchall()
    assert [(r["func_name"], r["lineno"]) for r in ranked] == [("parse", 40), ("emit", 5), ("parse", 10)]


def test_set_issue_body_langs_distinguishes_unparsed_from_empty(store):
    store.issue_records([IssueRecord(
        project="demo", issue_no=5, title="crash", state="open", is_bug=True,
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="x",
    )])

    def raw_langs() -> str | None:
        return store.conn.execute("SELECT body_langs FROM issue WHERE issue_no = 5").fetchone()["body_langs"]

    assert raw_langs() is None, "未解析前必须是 NULL，供 enrich 子命令挑选样本"
    store.set_issue_body_langs("demo", 5, ())
    assert raw_langs() == "", "解析过但没有代码块要存空串，不能仍是 NULL"
    store.set_issue_body_langs("demo", 5, ("python", "bash"))
    assert raw_langs() == "python,bash"
    # 项目不匹配时不能误改其他项目的同名 issue
    store.set_issue_body_langs("other", 5, ("python",))
    assert raw_langs() == "python,bash"


def test_analysis_run_lifecycle_records_versions_and_preserves_coverage(store):
    store.start_run("run-1", tool_versions={"python": "3.11.4", "coverage": "7.18.0"},
                    notes="offline e2e")
    store.finish_run("run-1", coverage_pct=86.5)
    row = store.conn.execute("SELECT * FROM analysis_run WHERE run_id = 'run-1'").fetchone()
    assert json.loads(row["tool_versions"]) == {"python": "3.11.4", "coverage": "7.18.0"}
    assert row["notes"] == "offline e2e"
    assert row["started_at"] > 0 and row["finished_at"] is not None
    assert row["coverage_pct"] == 86.5

    # finish 时不再提供覆盖率，不能把已有数值冲成 NULL
    store.finish_run("run-1")
    assert store.conn.execute(
        "SELECT coverage_pct FROM analysis_run WHERE run_id = 'run-1'").fetchone()[0] == 86.5

    # 同一 run_id 再 start 是 upsert：更新元信息但不多出第二行
    store.start_run("run-1", tool_versions={"python": "3.12.0"}, notes="rerun")
    rows = store.conn.execute("SELECT tool_versions, notes FROM analysis_run WHERE run_id = 'run-1'").fetchall()
    assert len(rows) == 1
    assert json.loads(rows[0]["tool_versions"]) == {"python": "3.12.0"}
    assert rows[0]["notes"] == "rerun"


def test_findings_filters_by_run_and_round_trips_all_fields(store):
    created = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    first_id = store.add_finding(_finding(
        "r1", created_at=created, upstream_issue="https://example.invalid/issues/1"))
    store.add_finding(_finding("r2", func_name="clamp", verdict="bad_contract", confidence="medium"))

    assert first_id > 0
    assert store.findings("r1") == [_finding(
        "r1", created_at=created, upstream_issue="https://example.invalid/issues/1")]
    assert len(store.findings()) == 2
    assert {f.run_id for f in store.findings()} == {"r1", "r2"}
    assert store.findings("missing") == []

    got = store.findings("r1")[0]
    assert got.created_at == created, "created_at 以 UTC epoch 秒往返，且必须带时区"
    assert got.created_at.tzinfo is not None


def test_counts_aggregates_across_tables_and_isolates_projects(store):
    ts = datetime(2026, 1, 2, tzinfo=timezone.utc)
    store.commit_facts([
        CommitFact(sha="a" * 40, project="demo", author="alice <a@x>", ts=ts,
                   message="Fix crash", is_bugfix=True, added=3, deleted=1,
                   files=(("pkg/a.py", 3, 1), ("README.md", 0, 0)),
                   bugfix_strong=True, bugfix_rules=("verb-defect",)),
        CommitFact(sha="b" * 40, project="demo", author="bob <b@x>", ts=ts,
                   message="Merge branch", is_bugfix=False, added=0, deleted=0,
                   is_merge=True, parent_count=2),
        CommitFact(sha="c" * 40, project="other", author="carol <c@x>", ts=ts,
                   message="Add module", is_bugfix=False, added=1, deleted=0,
                   files=(("pkg/b.py", 1, 0),)),
    ])
    store.issue_records([IssueRecord(
        project="demo", issue_no=1, title="t", state="open", is_bug=True,
        opened_at=ts, body="",
    )])
    assert store.counts("demo") == {
        "commits": 2, "bugfix_commits": 1, "merge_commits": 1, "commit_files": 2,
        "touched_files": 2, "authors": 2, "issues": 1,
    }
    assert store.counts("other")["commits"] == 1
    assert store.counts("other")["issues"] == 0


def test_timestamps_are_normalized_to_utc_on_write(store):
    aware = datetime(2026, 1, 2, 11, 4, 5, tzinfo=timezone(timedelta(hours=8)))
    naive = datetime(2026, 1, 2, 3, 4, 5)
    for sha, ts in (("a" * 40, aware), ("b" * 40, naive)):
        store.commit_facts([CommitFact(
            sha=sha, project="demo", author="dev <d@e>", ts=ts,
            message="tz probe", is_bugfix=False, added=0, deleted=0,
        )])
    rows = {r["sha"]: r for r in store.conn.execute("SELECT sha, ts, ts_iso FROM commit_fact")}
    assert rows["a" * 40]["ts"] == rows["b" * 40]["ts"] == 1767323045
    assert rows["a" * 40]["ts_iso"] == rows["b" * 40]["ts_iso"] == "2026-01-02T03:04:05Z"


def test_context_manager_closes_connection_on_exit(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as s:
        assert s.counts("demo")["commits"] == 0
    with pytest.raises(sqlite3.ProgrammingError):
        s.conn.execute("SELECT 1")
