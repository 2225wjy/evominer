"""ranking.rank() 端到端测试（issue #5）。"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evominer.mining.metrics import _CODE_SQL
from evominer.store import EvidenceStore
from evominer.structure.ranking import is_production_python, rank
from evominer.types import CommitFact


def _commit(sha: str, project: str, files, is_merge: bool = False) -> CommitFact:
    added = sum(a for _, a, _ in files)
    deleted = sum(d for _, _, d in files)
    return CommitFact(
        sha=sha, project=project, author="dev <d@e>",
        ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
        message="Fix bug" if not is_merge else "Merge branch",
        is_bugfix=not is_merge, added=added, deleted=deleted,
        files=tuple(files), is_merge=is_merge, parent_count=2 if is_merge else 1,
    )


@pytest.fixture
def store(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as s:
        yield s


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "docs").mkdir()
    (root / "examples").mkdir()
    (root / "pkg" / "calc.py").write_text(
        "def add(a, b):\n"
        "    return a + b\n"
        "\n"
        "def guarded(xs, i):\n"
        "    if i < len(xs):\n"
        "        return xs[i]\n"
        "    return None\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_calc.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    (root / "docs" / "conf.py").write_text("x = 1\n", encoding="utf-8")
    (root / "examples" / "demo.py").write_text("y = 2\n", encoding="utf-8")
    (root / "test_root.py").write_text("def r():\n    pass\n", encoding="utf-8")
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    return root


def test_is_production_python_matches_m1_scope():
    assert is_production_python("pkg/calc.py") is True
    assert is_production_python("pkg/sub/mod.py") is True
    assert is_production_python("tests/test_calc.py") is False
    assert is_production_python("pkg/tests/helper.py") is False
    assert is_production_python("test_root.py") is False
    assert is_production_python("docs/conf.py") is False
    assert is_production_python("examples/demo.py") is False
    assert is_production_python("README.md") is False
    # 目录名 testsuite 不属于 tests/，M1 口径里保留
    assert is_production_python("foo/testsuite/basic.py") is True


def test_rank_end_to_end_writes_sorted_candidates(store, repo):
    store.commit_facts([
        _commit("a" * 40, "acme/calc", [("pkg/calc.py", 100, 20)]),
    ])
    rows = rank(store, "acme/calc", repo)
    assert rows, "应产出非空候选清单"
    assert [r.path for r in rows] == ["pkg/calc.py", "pkg/calc.py"]
    assert [r.score for r in rows] == sorted([r.score for r in rows], reverse=True)

    # 写库可被 EvidenceStore 读回（同库同表）
    stored = store.conn.execute(
        "SELECT func_name, lineno, score, metrics_json FROM candidate_function "
        "WHERE project = ? ORDER BY score DESC", ("acme/calc",),
    ).fetchall()
    assert len(stored) == len(rows)
    assert [r["func_name"] for r in stored] == [r.func_name for r in rows]
    payload = json.loads(stored[0]["metrics_json"])
    assert payload["cyclomatic"] == rows[0].cyclomatic
    assert payload["pattern_hits"] == list(rows[0].pattern_hits)
    assert payload["has_type_hints"] == rows[0].has_type_hints


def test_rank_pattern_hits_attributed_to_function(store, repo):
    store.commit_facts([_commit("b" * 40, "acme/calc", [("pkg/calc.py", 10, 0)])])
    rows = rank(store, "acme/calc", repo)
    by_name = {r.func_name: r for r in rows}
    # add 是无注解公开函数且做算术 → untyped-arith-public
    assert "untyped-arith-public" in by_name["add"].pattern_hits
    # guarded 有 len() 保护，不命中 unchecked-index
    assert "unchecked-index" not in by_name["guarded"].pattern_hits


def test_rank_churn_unknown_gets_half_factor(store, repo):
    # 没有任何 commit 记录（churn 查不到）→ blend_churn(0)=0.5
    rows_cold = rank(store, "acme/calc", repo)
    assert rows_cold
    # 有 churn 的版本：churn=100 → blend_churn(100)=1.0，应为冷版本的两倍
    store.commit_facts([_commit("c" * 40, "acme/calc", [("pkg/calc.py", 100, 0)])])
    rows_hot = rank(store, "acme/calc", repo)
    cold = {r.func_name: r.score for r in rows_cold}
    hot = {r.func_name: r.score for r in rows_hot}
    assert set(cold) == set(hot)
    for name in cold:
        assert cold[name] > 0
        assert abs(hot[name] / cold[name] - 2.0) < 0.02


def test_rank_executed_param_marks_flag_and_raises_score(store, repo):
    store.commit_facts([_commit("d" * 40, "acme/calc", [("pkg/calc.py", 100, 0)])])
    rows = rank(store, "acme/calc", repo)
    assert all(r.executed_at_runtime is False for r in rows)
    first = rows[0]
    rows_exec = rank(store, "acme/calc", repo, executed={(first.path, first.lineno)})
    hit = next(r for r in rows_exec if (r.path, r.lineno) == (first.path, first.lineno))
    assert hit.executed_at_runtime is True
    assert hit.score > first.score


def test_rank_skips_unparseable_and_non_production(store, repo):
    (repo / "pkg" / "broken.py").write_text("def f(:\n", encoding="utf-8")
    (repo / "pkg" / "notes.txt").write_text("def nope(): pass\n", encoding="utf-8")
    rows = rank(store, "acme/calc", repo)
    paths = {r.path for r in rows}
    assert paths == {"pkg/calc.py"}


def test_rank_is_idempotent(store, repo):
    store.commit_facts([_commit("e" * 40, "acme/calc", [("pkg/calc.py", 5, 0)])])
    first = rank(store, "acme/calc", repo)
    second = rank(store, "acme/calc", repo)
    assert first == second
    n, = store.conn.execute("SELECT COUNT(*) FROM candidate_function").fetchone()
    assert n == len(first)


def test_rank_top_n_limits_result(store, repo):
    rows = rank(store, "acme/calc", repo, top_n=1)
    assert len(rows) == 1


def test_is_production_python_matches_m1_code_sql():
    """与 M1 ``metrics._CODE_SQL`` 同口径：任一方改了 GLOB 规则另一边没跟上时测试变红。"""
    paths = [
        "pkg/calc.py", "pkg/sub/mod.py", "pkg/__init__.py", "setup.py",
        "tests/test_calc.py", "pkg/tests/helper.py", "tests/x/y.py",
        "test_root.py", "pkg/test_calc.py", "pkg/test_x/foo.py",
        "docs/conf.py", "examples/demo.py", "README.md",
        "foo/testsuite/basic.py", "src/a/b/c.py", "foo/docs/conf.py",
    ]
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cf (path TEXT)")
    conn.executemany("INSERT INTO cf VALUES (?)", [(p,) for p in paths])
    sql_kept = {r[0] for r in conn.execute(f"SELECT path FROM cf WHERE {_CODE_SQL}")}
    py_kept = {p for p in paths if is_production_python(p)}
    assert sql_kept == py_kept


def test_rank_warns_when_no_production_sources(tmp_path, store):
    """目录存在但无生产 .py 时发 RuntimeWarning，而不是静默返回空清单（PR #28 评审意见）。"""
    empty_repo = tmp_path / "empty"
    (empty_repo / "tests").mkdir(parents=True)
    (empty_repo / "tests" / "test_x.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    with pytest.warns(RuntimeWarning, match="没有找到生产"):
        rows = rank(store, "acme/empty", empty_repo)
    assert rows == []


def test_rank_preserves_existing_executed_flags(store, repo):
    """不带 executed 重跑 rank 时沿用库里已有的 executed_at_runtime 标记。"""
    store.commit_facts([_commit("f" * 40, "acme/calc", [("pkg/calc.py", 100, 0)])])
    first = rank(store, "acme/calc", repo)
    add = next(r for r in first if r.func_name == "add")

    marked = rank(store, "acme/calc", repo, executed={(add.path, add.lineno)})
    a1 = next(r for r in marked if r.func_name == "add")
    assert a1.executed_at_runtime is True

    again = rank(store, "acme/calc", repo)
    a2 = next(r for r in again if r.func_name == "add")
    assert a2.executed_at_runtime is True
    assert a2.score == a1.score

    reset = rank(store, "acme/calc", repo, executed=set())
    assert all(r.executed_at_runtime is False for r in reset)
