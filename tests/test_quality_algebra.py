"""M4 关系代数分析层（evominer/quality/algebra.py）测试：算子、churn 密度与口径对照。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from evominer.quality import (
    ChurnBucket,
    ChurnDensityReport,
    FileChurn,
    QualityAlgebra,
    VerdictGroup,
    churn_finding_density,
    file_churn_table,
    verdict_summary,
)
from evominer.store import EvidenceStore
from evominer.types import CandidateFunction, CommitFact, Finding

PROJECT = "acme/demo"
OTHER = "acme/other"


def _ts(month: int) -> datetime:
    return datetime(2026, month, 1, tzinfo=timezone.utc)


def _commit(sha: str, ts: datetime, files, *, project: str = PROJECT, is_merge: bool = False):
    return CommitFact(
        sha=sha,
        project=project,
        author="dev",
        ts=ts,
        message="msg",
        is_bugfix=False,
        added=sum(item[1] for item in files),
        deleted=sum(item[2] for item in files),
        files=tuple(files),
        is_merge=is_merge,
        parent_count=2 if is_merge else 1,
    )


def _candidate(project: str, path: str, func_name: str, lineno: int = 1) -> CandidateFunction:
    return CandidateFunction(
        project=project,
        path=path,
        func_name=func_name,
        lineno=lineno,
        cyclomatic=2,
        max_depth=1,
        has_type_hints=True,
        pattern_hits=(),
        executed_at_runtime=True,
        score=1.0,
    )


def _finding(project: str, func_name: str, *, run_id="run-1", verdict="real_bug", confidence="high"):
    return Finding(
        run_id=run_id,
        project=project,
        func_name=func_name,
        contract_src="lambda result: True",
        counterexample="x = 1",
        verdict=verdict,
        confidence=confidence,
    )


def _seed(store: EvidenceStore) -> None:
    store.commit_facts(
        [
            _commit(
                "s1",
                _ts(1),
                [("pkg/a.py", 10, 2), ("pkg/b.py", 4, 0), ("old/c.py", 8, 1)],
            ),
            _commit(
                "s2",
                _ts(2),
                [("pkg/a.py", 5, 5), ("new/c.py", 3, 0, "old/c.py")],
            ),
            _commit("s3", _ts(3), [("pkg/a.py", 100, 100)], is_merge=True),
            _commit("o1", _ts(1), [("x.py", 99, 0)], project=OTHER),
        ]
    )
    store.candidate_functions(
        [
            _candidate(PROJECT, "pkg/a.py", "func_a", 1),
            _candidate(PROJECT, "pkg/a.py", "func_a_second", 20),
            _candidate(PROJECT, "new/c.py", "func_c", 1),
            _candidate(PROJECT, "pkg/b.py", "func_b", 1),
            _candidate(OTHER, "x.py", "func_other", 1),
        ]
    )
    store.add_finding(_finding(PROJECT, "func_a", run_id="run-1"))
    store.add_finding(_finding(PROJECT, "func_a", run_id="run-2"))
    store.add_finding(
        _finding(PROJECT, "func_c", verdict="bad_contract", confidence="medium")
    )
    store.add_finding(_finding(PROJECT, "orphan", confidence="low"))
    store.add_finding(_finding(OTHER, "func_other"))


def _handwritten_file_table(store: EvidenceStore, project: str) -> list[FileChurn]:
    aliases = store.path_aliases(project)
    totals: dict[str, list[int]] = {}
    for path, added, deleted in store.conn.execute(
        """
        SELECT cf.path, SUM(cf.added), SUM(cf.deleted)
        FROM commit_file cf
        JOIN commit_fact f ON f.project = cf.project AND f.sha = cf.sha
        WHERE cf.project = ? AND f.is_merge = 0
        GROUP BY cf.path
        """,
        (project,),
    ):
        canon = aliases.get(path, path)
        acc = totals.setdefault(canon, [0, 0])
        acc[0] += int(added)
        acc[1] += int(deleted)
    counts: dict[str, int] = {}
    for path, n in store.conn.execute(
        """
        SELECT c.path, COUNT(DISTINCT f.id)
        FROM finding f
        JOIN candidate_function c
          ON c.project = f.project AND c.func_name = f.func_name
        WHERE f.project = ?
        GROUP BY c.path
        """,
        (project,),
    ):
        canon = aliases.get(path, path)
        counts[canon] = counts.get(canon, 0) + int(n)
    rows = [
        FileChurn(path=path, added=added, deleted=deleted, churn=added + deleted,
                  findings=counts.get(path, 0))
        for path, (added, deleted) in totals.items()
    ]
    return sorted(rows, key=lambda r: (-r.churn, r.path))


def test_selection_projection_join_and_equijoin_on_fixture(tmp_path: Path):
    with EvidenceStore(tmp_path / "ops.db") as store:
        _seed(store)
        qa = QualityAlgebra(store)

        files = qa.relation("commit_file")
        demo_files = qa.select(files, files.attr("project") == PROJECT)
        assert len(qa.collect(demo_files)) == 6
        assert {row[0] for row in qa.collect(qa.project(demo_files, "sha"))} == {"s1", "s2", "s3"}

        facts = qa.relation("commit_fact")
        non_merge = qa.project(
            qa.select(
                facts,
                (facts.attr("project") == PROJECT) & (facts.is_merge == 0),
            ),
            "sha",
            "project",
        )
        joined = qa.join(
            qa.project(demo_files, "sha", "project", "path", "added", "deleted"),
            non_merge,
        )
        assert joined.schema().names() == ("sha", "project", "path", "added", "deleted")
        assert {row[0] for row in qa.collect(joined)} == {"s1", "s2"}
        assert len(qa.collect(joined)) == 5

        equi = qa.equijoin(
            qa.project(demo_files, "sha", "path", "added", "deleted"),
            qa.project(facts, "sha", "is_merge"),
            "sha",
            "sha",
        )
        assert "is_merge" in equi.schema().names()
        assert len(qa.collect(qa.select(equi, equi.is_merge == 0))) == 5

        sql = qa.sql(qa.select(files, files.attr("project") == PROJECT))
        assert "SELECT" in sql.upper()
        assert PROJECT in sql


def test_file_churn_table_matches_handwritten_sql_and_hotspots(tmp_path: Path):
    with EvidenceStore(tmp_path / "churn.db") as store:
        _seed(store)
        rows = file_churn_table(store, PROJECT)
        assert rows == _handwritten_file_table(store, PROJECT)
        assert rows == [
            FileChurn(path="pkg/a.py", added=15, deleted=7, churn=22, findings=2),
            FileChurn(path="new/c.py", added=11, deleted=1, churn=12, findings=1),
            FileChurn(path="pkg/b.py", added=4, deleted=0, churn=4, findings=0),
        ]
        assert dict(store.hotspots(PROJECT, top_n=10)) == {
            row.path: row.churn for row in rows
        }


def test_churn_finding_density_buckets_and_overrides(tmp_path: Path):
    with EvidenceStore(tmp_path / "density.db") as store:
        _seed(store)
        report = churn_finding_density(store, PROJECT)
        assert isinstance(report, ChurnDensityReport)
        assert report.project == PROJECT
        assert report.median_churn == pytest.approx(12.0)
        assert report.threshold == pytest.approx(12.0)
        assert (report.files, report.findings, report.unattributed_findings) == (3, 3, 1)
        assert report.high == ChurnBucket(
            label="high", files=2, churn=34, findings=3, findings_per_file=1.5
        )
        assert report.low == ChurnBucket(
            label="low", files=1, churn=4, findings=0, findings_per_file=0.0
        )

        strict = churn_finding_density(store, PROJECT, threshold=25)
        assert strict.threshold == 25.0
        assert strict.high == ChurnBucket(
            label="high", files=0, churn=0, findings=0, findings_per_file=0.0
        )
        assert strict.low == ChurnBucket(
            label="low", files=3, churn=38, findings=3, findings_per_file=1.0
        )

        zero_cut = churn_finding_density(store, PROJECT, threshold=0)
        assert zero_cut.high.files == 3 and zero_cut.high.findings_per_file == 1.0
        assert zero_cut.low.files == 0 and zero_cut.low.findings_per_file == 0.0


def test_verdict_summary_groups_and_filters(tmp_path: Path):
    with EvidenceStore(tmp_path / "verdicts.db") as store:
        _seed(store)
        assert verdict_summary(store) == [
            VerdictGroup(project=PROJECT, verdict="bad_contract", confidence="medium", findings=1),
            VerdictGroup(project=PROJECT, verdict="real_bug", confidence="high", findings=2),
            VerdictGroup(project=PROJECT, verdict="real_bug", confidence="low", findings=1),
            VerdictGroup(project=OTHER, verdict="real_bug", confidence="high", findings=1),
        ]
        assert verdict_summary(store, PROJECT) == [
            VerdictGroup(project=PROJECT, verdict="bad_contract", confidence="medium", findings=1),
            VerdictGroup(project=PROJECT, verdict="real_bug", confidence="high", findings=2),
            VerdictGroup(project=PROJECT, verdict="real_bug", confidence="low", findings=1),
        ]
        assert verdict_summary(store, "acme/empty") == []


def test_empty_project_and_argument_validation(tmp_path: Path):
    with EvidenceStore(tmp_path / "empty.db") as store:
        assert file_churn_table(store, "acme/empty") == []
        empty = churn_finding_density(store, "acme/empty")
        assert (empty.threshold, empty.median_churn) == (0.0, 0.0)
        assert (empty.files, empty.findings, empty.unattributed_findings) == (0, 0, 0)
        for bucket in (empty.high, empty.low):
            assert (bucket.files, bucket.churn, bucket.findings, bucket.findings_per_file) == (
                0, 0, 0, 0.0
            )
        assert verdict_summary(store) == []

        store.add_finding(_finding("acme/empty", "orphan"))
        orphaned = churn_finding_density(store, "acme/empty")
        assert (orphaned.files, orphaned.findings, orphaned.unattributed_findings) == (0, 0, 1)

        with pytest.raises(ValueError, match="project"):
            file_churn_table(store, "   ")
        with pytest.raises(ValueError, match="project"):
            churn_finding_density(store, "")
        with pytest.raises(ValueError, match="project"):
            verdict_summary(store, "  ")
        with pytest.raises(ValueError, match="threshold"):
            churn_finding_density(store, PROJECT, threshold=-1)
        with pytest.raises(ValueError, match="threshold"):
            churn_finding_density(store, PROJECT, threshold=True)
