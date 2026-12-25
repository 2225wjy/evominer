"""CLI 与端到端串联测试：小仓库 → 扫描 → 存证库 → 指标输出。

不联网：`issues` 的联网路径由 test_github_api.py 用假 transport 覆盖。
"""

import json
import subprocess
from pathlib import Path

import pytest

from evominer.mining.cli import PROJECTS, _resolve_project, build_parser, main
from evominer.mining.metrics import bugfix_stats
from evominer.store import EvidenceStore


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def small_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "dev")
    _git(repo, "config", "user.email", "dev@example.com")
    for i, (msg, body) in enumerate([
        ("Add core module", "core.py"),
        ("Fix crash when the list is empty", "core.py"),
        ("Fix typo in docs", "README.md"),
        ("Add helper", "util.py"),
    ]):
        (repo / body).write_text(f"line {i}\n" * (i + 2), encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", msg)
    return repo


def test_short_names_and_full_names_both_resolve():
    assert _resolve_project("flask") == ("pallets/flask", "flask")
    assert _resolve_project("psf/requests") == ("psf/requests", "requests")
    assert _resolve_project("some/other") == ("some/other", "other")
    assert {v["repo"] for v in PROJECTS.values()} == {"pallets/flask", "psf/requests", "pallets/jinja"}


def test_unknown_short_name_fails_loudly():
    with pytest.raises(SystemExit) as exc:
        _resolve_project("django")
    assert "未知项目" in str(exc.value)


def test_commits_subcommand_fills_the_store(small_repo, tmp_path, capsys):
    db = str(tmp_path / "evidence.db")
    rc = main(["--db", db, "commits", "--project", "pallets/jinja", "--repo", str(small_repo)])
    assert rc == 0
    with EvidenceStore(db) as store:
        stats = bugfix_stats(store, "pallets/jinja")
    assert stats.total == 4
    assert stats.bugfix == 1, "Fix typo in docs 应被排除项过滤"
    out = capsys.readouterr().out
    assert "缺陷修复 1" in out


def test_commits_is_idempotent_on_rerun(small_repo, tmp_path):
    db = str(tmp_path / "idem.db")
    argv = ["--db", db, "commits", "--project", "acme/small", "--repo", str(small_repo)]
    main(argv)
    main(argv)
    with EvidenceStore(db) as store:
        n = store.conn.execute("SELECT COUNT(*) AS c FROM commit_fact").fetchone()["c"]
    assert n == 4, "重跑必须 upsert，不能翻倍"


def test_missing_repo_directory_exits_with_hint(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["commits", "--project", "flask", "--repo", str(tmp_path / "nope")])
    assert "先跑 clone" in str(exc.value)


def test_rules_subcommand_writes_appendix_table(tmp_path):
    out = tmp_path / "rules.md"
    assert main(["rules", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("| 规则 | 作用域 | 正则原文 |")
    assert "verb-defect" in text and "bare-fix-imperative" in text
    assert "\\|" in text, "正则里的 | 必须转义，否则 Markdown 表格会断列"


def test_metrics_subcommand_emits_both_json_and_markdown(small_repo, tmp_path, capsys):
    db = str(tmp_path / "m.db")
    main(["--db", db, "commits", "--project", "acme/small", "--repo", str(small_repo)])
    json_path = tmp_path / "metrics.json"
    md_path = tmp_path / "metrics.md"
    assert main(["--db", db, "metrics", "--project", "acme/small",
                 "--json", str(json_path), "--md", str(md_path)]) == 0
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["project"] == "acme/small"
    assert payload["bugfix"]["total"] == 4
    assert md_path.read_text(encoding="utf-8").startswith("## acme/small")
    assert "run_id=" in capsys.readouterr().err


def test_run_id_defaults_to_a_timestamp(small_repo, tmp_path):
    db = str(tmp_path / "r.db")
    main(["--db", db, "commits", "--project", "acme/small", "--repo", str(small_repo)])
    with EvidenceStore(db) as store:
        row = store.conn.execute("SELECT run_id, started_at, finished_at FROM analysis_run").fetchone()
    assert row["run_id"].startswith("run-") and row["finished_at"] is not None


def test_parser_requires_a_subcommand():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
