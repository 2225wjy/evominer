"""M2 CLI 测试（python -m evominer.structure）。"""

from evominer.store import EvidenceStore
from evominer.structure import cli
from evominer.structure.cli import build_parser, main
from evominer.structure.runtime import TraceResult


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    return repo


def test_build_parser_accepts_rank_and_trace():
    p = build_parser()
    a = p.parse_args(["--db", "x.db", "rank", "--project", "acme/calc", "--repo", "r"])
    assert (a.db, a.command, a.project, a.repo, a.top_n) == ("x.db", "rank", "acme/calc", "r", None)

    b = p.parse_args(["--db", "x.db", "trace", "--project", "acme/calc", "--repo", "r", "--depth", "8"])
    assert (b.command, b.depth, b.pytest_args) == ("trace", 8, [])


def test_rank_command_writes_candidates_and_prints_summary(tmp_path, capsys):
    repo = _repo(tmp_path)
    db = tmp_path / "q.db"
    rc = main(["--db", str(db), "rank", "--project", "acme/calc", "--repo", str(repo)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "acme/calc: 写入 1 个候选函数" in out
    assert "add" in out
    with EvidenceStore(db) as store:
        n, = store.conn.execute(
            "SELECT COUNT(*) FROM candidate_function WHERE project = ?", ("acme/calc",)
        ).fetchone()
    assert n == 1


def test_rank_command_top_n(tmp_path, capsys):
    repo = _repo(tmp_path)
    db = tmp_path / "q.db"
    assert main(["--db", str(db), "rank", "--project", "acme/calc",
                 "--repo", str(repo), "--top-n", "0"]) == 0
    assert "写入 0 个候选函数" in capsys.readouterr().out


def test_trace_command_prints_reach_rate(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    db = tmp_path / "q.db"
    monkeypatch.setattr(
        cli, "trace_pytest",
        lambda repo_dir, *a, depth=60: TraceResult(executed_lines=frozenset()),
    )
    rc = main(["--db", str(db), "trace", "--project", "acme/calc", "--repo", str(repo)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "触达率 0.00% (0/1)" in out
