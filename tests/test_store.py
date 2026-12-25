from datetime import datetime, timezone

import pytest

from evominer.store import SCHEMA_VERSION, EvidenceStore
from evominer.types import CommitFact, IssueRecord, Finding


def _fact(sha="a" * 40, **kw):
    base = dict(
        sha=sha, project="demo", author="dev <d@e>", ts=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        message="fix: crash on empty list", is_bugfix=True, added=10, deleted=2,
        files=(("pkg/a.py", 10, 2),),
    )
    base.update(kw)
    return CommitFact(**base)


@pytest.fixture
def store(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as s:
        yield s


def test_creates_all_frozen_tables(store):
    names = {r["name"] for r in store.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"commit_fact", "commit_file", "issue", "candidate_function",
            "finding", "analysis_run", "meta"} <= names
    # 提交表刻意不叫 commit：它是 SQLite 保留字，会让 CREATE TABLE 直接语法失败
    assert "commit" not in names


def test_counts_on_empty_project(store):
    assert store.counts("nope") == {
        "commits": 0, "bugfix_commits": 0, "merge_commits": 0, "commit_files": 0,
        "touched_files": 0, "authors": 0, "issues": 0,
    }


def test_commit_facts_is_upsert_not_append(store):
    assert store.commit_facts([_fact()]) == 1
    assert store.commit_facts([_fact(message="edited")]) == 1
    n, = store.conn.execute("SELECT COUNT(*) FROM commit_fact").fetchone()
    nf, = store.conn.execute("SELECT COUNT(*) FROM commit_file").fetchone()
    assert (n, nf) == (1, 1)
    msg, = store.conn.execute("SELECT message FROM commit_fact").fetchone()
    assert msg == "edited"


def test_hotspots_excludes_merge_commits(store):
    store.commit_facts([_fact(sha="b" * 40)])
    store.commit_facts([
        _fact(sha="c" * 40, is_merge=True, parent_count=2, added=9000, deleted=9000,
              files=(("pkg/a.py", 9000, 9000),)),
    ])
    assert store.hotspots("demo", top_n=5) == [("pkg/a.py", 12)]  # 10 added + 2 deleted
    assert store.counts("demo")["merge_commits"] == 1


def test_hotspots_sums_across_commits_and_orders_desc(store):
    store.commit_facts([
        _fact(sha="d" * 40, files=(("low.py", 1, 1),)),
        _fact(sha="e" * 40, files=(("high.py", 50, 50), ("low.py", 1, 1))),
    ])
    # churn 跨提交求和：low.py 两次各 1+1
    assert store.hotspots("demo") == [("high.py", 100), ("low.py", 4)]


def test_rename_tuple_is_accepted(store):
    store.commit_facts([_fact(sha="f" * 40, files=(("new.py", 3, 1, "old.py"),))])
    row = store.conn.execute("SELECT path, renamed_from FROM commit_file").fetchone()
    assert (row["path"], row["renamed_from"]) == ("new.py", "old.py")


def test_empty_input_writes_nothing(store):
    assert store.commit_facts([]) == 0
    assert store.issue_records([]) == 0
    assert store.counts("demo")["commits"] == 0


def test_issue_upsert_keeps_existing_closing_pr(store):
    issue = IssueRecord(project="demo", issue_no=7, title="boom", state="closed", is_bug=True,
                        opened_at=datetime(2026, 2, 1, tzinfo=timezone.utc), body="trace",
                        closed_at=datetime(2026, 2, 9, tzinfo=timezone.utc), labels=("bug",),
                        closing_pr=101)
    assert store.issue_records([issue]) == 1
    # 第二轮 API 没带回 closing_pr，应保留旧值而不是清空
    store.issue_records([IssueRecord(
        project="demo", issue_no=7, title="boom", state="closed", is_bug=True,
        opened_at=datetime(2026, 2, 1, tzinfo=timezone.utc), body="trace")])
    got = store.conn.execute("SELECT closing_pr, labels FROM issue").fetchone()
    assert got["closing_pr"] == 101
    assert got["labels"] == ""


def test_finding_round_trips_through_evominer_class(store):
    f = Finding(run_id="r1", project="demo", func_name="reciprocal",
               contract_src="@require(lambda x: x > 0)",
               counterexample="reciprocal(101)", verdict="real_bug", confidence="high")
    assert store.add_finding(f) > 0
    back = store.findings("r1")
    assert back[0].func_name == "reciprocal"
    assert back[0].verdict == "real_bug"
    assert back[0].upstream_issue is None


def test_schema_version_mismatch_refuses_to_run_quietly(tmp_path):
    path = tmp_path / "evidence.db"
    with EvidenceStore(path) as s:
        s.conn.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
        s.conn.commit()
    with pytest.raises(Exception) as exc:
        EvidenceStore(path)
    assert "schema" in str(exc.value).lower() or "999" in str(exc.value)


def test_persists_across_reopen(tmp_path):
    path = tmp_path / "evidence.db"
    with EvidenceStore(path) as s:
        s.commit_facts([_fact()])
    with EvidenceStore(path) as s:
        assert s.counts("demo")["commits"] == 1


def test_ts_stored_as_utc_epoch(store):
    store.commit_facts([_fact()])
    row = store.conn.execute("SELECT ts, ts_iso FROM commit_fact").fetchone()
    assert row["ts"] == 1767323045
    assert row["ts_iso"] == "2026-01-02T03:04:05Z"


def test_schema_version_is_positive_and_recorded_on_creation(tmp_path):
    """不硬编码具体数字（每次演进都要改测试），但必须验证"代码期望的版本"
    与"新建库写入的版本"一致 —— 不一致意味着迁移逻辑漏了写入。"""
    assert isinstance(SCHEMA_VERSION, int) and SCHEMA_VERSION >= 1
    with EvidenceStore(tmp_path / "v.db") as s:
        row = s.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert int(row["value"]) == SCHEMA_VERSION


def test_bugfix_audit_columns_round_trip(store):
    store.commit_facts([
        _fact(sha="b" * 40, bugfix_strong=True, bugfix_rules=("verb-defect", "bare-fix-imperative")),
        _fact(sha="c" * 40, is_bugfix=False, bugfix_strong=False, bugfix_rules=()),
    ])
    rows = {r["sha"]: r for r in store.conn.execute("SELECT sha, bugfix_strong, bugfix_rules FROM commit_fact")}
    assert rows["b" * 40]["bugfix_strong"] == 1
    assert rows["b" * 40]["bugfix_rules"] == "verb-defect,bare-fix-imperative"
    # 无命中规则时存 NULL 而不是空串，`COUNT(bugfix_rules)` 才有意义
    assert rows["c" * 40]["bugfix_rules"] is None


def test_strict_and_loose_bugfix_counts_can_both_be_read(store):
    """报告第 6 章要同时给两个口径，二者必须能从同一张表算出且大小关系正确。"""
    store.commit_facts([
        _fact(sha="d" * 40, bugfix_strong=True),
        _fact(sha="e" * 40, bugfix_strong=True),
        _fact(sha="f" * 40, bugfix_strong=False),  # 仅裸 fix 弱规则
        _fact(sha="g" * 40, is_bugfix=False, bugfix_strong=False),
    ])
    loose = store.counts("demo")["bugfix_commits"]
    strict = store.conn.execute(
        "SELECT COUNT(*) AS n FROM commit_fact WHERE project='demo' AND bugfix_strong=1"
    ).fetchone()["n"]
    assert (loose, strict) == (3, 2)
