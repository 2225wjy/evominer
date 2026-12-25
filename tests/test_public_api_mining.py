"""M1 演化挖掘公共接口契约测试。

补齐 `test_gitlog.py` / `test_cli.py` 没有覆盖到的公共入口行为：
`scan_history` 的 author/since 过滤、`clone_if_absent` 的离线复用与拒绝覆盖、
`count_commits(no_merges=True)`、`ScanReport` 的 Markdown 行格式，
以及 `enrich` 子命令在没有待补全 issue 时不得触网。
"""

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evominer.mining.cli import main
from evominer.mining.gitlog import (
    GitError,
    ScanReport,
    clone_if_absent,
    count_commits,
    head_sha,
    repo_is_valid,
    scan_history,
)
from evominer.store import EvidenceStore
from evominer.types import IssueRecord


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    full_env = {**os.environ, **(env or {})}
    proc = subprocess.run(["git", "-C", str(repo)] + list(args),
                          capture_output=True, text=True, env=full_env)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture
def dated_repo(tmp_path: Path) -> Path:
    """三个提交、两个作者、三个不同月份，用于验证 git log 过滤参数。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "dev")
    _git(repo, "config", "user.email", "dev@example.com")
    commits = [
        ("alice", "2026-01-10T12:00:00+00:00", "Add core module", "core.py", "v1\n"),
        ("bob", "2026-02-10T12:00:00+00:00", "Fix crash on empty input", "core.py", "v2\n"),
        ("alice", "2026-03-10T12:00:00+00:00", "Fix error in parser", "parser.py", "v1\n"),
    ]
    for author, date, msg, filename, content in commits:
        (repo / filename).write_text(content, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "-c", f"user.name={author}", "-c", f"user.email={author}@example.com",
             "commit", "-qm", msg,
             env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
    return repo


def test_scan_history_author_and_since_filters(dated_repo, tmp_path):
    all_facts = list(scan_history(dated_repo, "acme/dated"))
    assert [f.message.strip() for f in all_facts] == [
        "Fix error in parser", "Fix crash on empty input", "Add core module",
    ]

    alice = list(scan_history(dated_repo, "acme/dated", author="alice"))
    assert {f.author for f in alice} == {"alice <alice@example.com>"}
    assert [f.message.strip() for f in alice] == ["Fix error in parser", "Add core module"]

    recent = list(scan_history(dated_repo, "acme/dated", since="2026-02-01"))
    assert [f.message.strip() for f in recent] == ["Fix error in parser", "Fix crash on empty input"]

    both = list(scan_history(dated_repo, "acme/dated", author="alice", since="2026-02-01"))
    assert [f.message.strip() for f in both] == ["Fix error in parser"]
    assert both[0].is_bugfix and both[0].bugfix_strong


def test_clone_if_absent_reuses_existing_repo_and_refuses_foreign_dir(dated_repo, tmp_path):
    dest = tmp_path / "cloned"
    assert not repo_is_valid(dest)
    assert clone_if_absent(str(dated_repo), dest) == dest
    assert repo_is_valid(dest)
    assert count_commits(dest) == 3

    # 目标已是有效仓库时直接复用，不会重新克隆覆盖
    first_head = head_sha(dest)
    (dated_repo / "extra.py").write_text("x = 1\n", encoding="utf-8")
    _git(dated_repo, "add", "-A")
    _git(dated_repo, "commit", "-qm", "Add extra")
    assert clone_if_absent(str(dated_repo), dest) == dest
    assert head_sha(dest) == first_head

    # 非空且不是 git 仓库的目录必须拒绝覆盖，原文件不能被清掉
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("not a repo", encoding="utf-8")
    with pytest.raises(GitError):
        clone_if_absent(str(dated_repo), foreign)
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "not a repo"


def test_count_commits_can_exclude_merges(tmp_path):
    repo = tmp_path / "merged"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "dev")
    _git(repo, "config", "user.email", "dev@example.com")

    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "Add a")
    _git(repo, "checkout", "-qb", "feature")
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "Add b")
    _git(repo, "checkout", "-q", "main")
    (repo / "c.py").write_text("c = 3\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "Add c")
    _git(repo, "merge", "--no-ff", "-m", "Merge feature", "feature")

    assert count_commits(repo) == 4
    assert count_commits(repo, no_merges=True) == 3

    facts = {f.message.strip(): f for f in scan_history(repo, "acme/merged")}
    merge = facts["Merge feature"]
    assert merge.is_merge is True and merge.parent_count == 2
    assert merge.files == (), "合并提交没有 numstat，不能虚构文件变更"
    assert facts["Add b"].is_merge is False


def test_scan_report_markdown_row_formats_bugfix_rate():
    report = ScanReport(project="acme/demo", head="a" * 40, total=10, merges=2,
                        bugfix=2, binary_or_zero_diff=0, files_touched=3)
    assert report.as_markdown_row() == "| acme/demo | `aaaaaaaa` | 10 | 2 | 2 | 25.0% | 3 |"

    degenerate = ScanReport(project="p", head="b" * 40, total=1, merges=1,
                            bugfix=0, binary_or_zero_diff=0, files_touched=0)
    assert "n/a" in degenerate.as_markdown_row()


def test_enrich_subcommand_with_no_pending_issues_is_a_noop(tmp_path, capsys):
    db = str(tmp_path / "enrich.db")
    assert main(["--db", db, "enrich", "--project", "acme/small"]) == 0
    assert "没有待补全的 issue" in capsys.readouterr().out

    with EvidenceStore(db) as store:
        store.issue_records([IssueRecord(
            project="acme/small", issue_no=1, title="t", state="open", is_bug=False,
            opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="x",
            body_langs=("python",),
        )])
    assert main(["--db", db, "enrich", "--project", "acme/small"]) == 0
    assert "没有待补全的 issue" in capsys.readouterr().out
