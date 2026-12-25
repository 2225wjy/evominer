"""M1 CLI 未覆盖分支回归：分批写入、异常上报、issues / enrich / run 与错误码。

`test_cli.py` 覆盖了 commits / metrics / rules 的正常路径；这里补 #19 列出的
`evominer/mining/cli.py` 覆盖缺口：批次阈值刷新、脏时间戳异常统计、
GitError / RateLimitError 退出码、时间线补全与配额中止、enrich 的抓取成功/失败，
以及 Markdown 的 churn 对比 / 反复出问题 / 巴士因子三个分段。
全部离线：GitHub 客户端与 requests.Session 用替身替换。
"""

from __future__ import annotations

import builtins
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import requests

from evominer.mining import cli
from evominer.mining.cli import _jsonable, main
from evominer.mining.github_api import RateLimitError
from evominer.mining.metrics import BugfixStats
from evominer.store import EvidenceStore
from evominer.types import CommitFact, IssueRecord

RAW_ISSUES = [
    {
        "number": 1, "title": "Crash on empty input", "state": "closed",
        "labels": [{"name": "bug"}],
        "created_at": "2026-01-01T00:00:00Z", "closed_at": "2026-01-03T00:00:00Z",
        "body": "fix crash",
    },
    {
        "number": 2, "title": "Add a feature", "state": "open", "labels": [],
        "created_at": "2026-01-02T00:00:00Z", "closed_at": None, "body": "",
    },
    {
        "number": 3, "title": "PR that closes #1", "state": "closed", "labels": [],
        "created_at": "2026-01-02T00:00:00Z", "closed_at": "2026-01-03T00:00:00Z",
        "body": "", "pull_request": {"url": "https://api.github.com/repos/acme/app/pulls/3"},
    },
]


class _FakeGitHubClient:
    """替身：不联网，记录 timeline 调用，可按需抛 RateLimitError。"""

    def __init__(self, token=None, cache_dir=None, budget=None):
        self.spent = 1
        self.from_cache = 2
        self.rate = {"remaining": 4998}
        self.timeline_calls: list[int] = []
        self.fail_issues = False
        self.fail_timeline = False

    def issues(self, project, *, state="all", max_issues=None, labels=None):
        if self.fail_issues:
            raise RateLimitError("GitHub API 剩余配额 0 < 阈值 3")
        return iter(RAW_ISSUES)

    def timeline(self, project, issue_no):
        self.timeline_calls.append(issue_no)
        if self.fail_timeline:
            raise RateLimitError("配额保护中止")
        return [{
            "event": "cross-referenced",
            "source": {"issue": {
                "pull_request": {"url": "https://api.github.com/repos/acme/app/pulls/42"},
                "state": "closed", "number": 42,
            }},
        }]


def _install_fake_client(monkeypatch, **flags) -> _FakeGitHubClient:
    client = _FakeGitHubClient()
    for key, value in flags.items():
        setattr(client, key, value)
    monkeypatch.setattr(cli, "GitHubClient", lambda **kwargs: client)
    return client


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def _make_repo(path: Path, n: int) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "dev")
    _git(path, "config", "user.email", "dev@example.com")
    for i in range(n):
        (path / "mod.py").write_text(f"x = {i}\n", encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-qm", f"Add change {i}")
    return path


def test_commits_flushes_in_batches_and_reports_dirty_timestamps(
    monkeypatch, tmp_path, capsys
):
    repo = _make_repo(tmp_path / "batch", n=3)
    real_scan = cli.scan_history

    def scan_with_dirty_timestamps(repo_dir, project, *, on_anomaly=None, **kwargs):
        if on_anomaly is not None:
            on_anomaly("invalid-offset", "deadbeef 2011-09-08T02:38:50+518:00")
            on_anomaly("invalid-offset", "cafebabe 2011-09-09T02:38:50+518:00")
        yield from real_scan(repo_dir, project, on_anomaly=on_anomaly, **kwargs)

    monkeypatch.setattr(cli, "scan_history", scan_with_dirty_timestamps)
    monkeypatch.setattr(cli, "BATCH", 2)
    db = str(tmp_path / "batch.db")
    rc = main(["--db", db, "--run-id", "run-batch", "commits",
               "--project", "acme/small", "--repo", str(repo)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "写入 3 条提交" in captured.out
    assert "已写入 2" in captured.err, "达到 BATCH 阈值时要落库并打印进度"
    assert "数据异常 invalid-offset: 2 条" in captured.err
    assert "cafebabe 2011-09-09T02:38:50+518:00" in captured.err
    with EvidenceStore(db) as store:
        assert store.counts("acme/small")["commits"] == 3


def test_commits_on_non_git_directory_returns_exit_code_2(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    rc = main(["--db", str(tmp_path / "giterr.db"), "--run-id", "run-git-err",
               "commits", "--project", "acme/nope", "--repo", str(plain)])
    assert rc == 2
    assert "git 错误" in capsys.readouterr().err


def test_issues_subcommand_writes_records_and_attaches_closing_pr(
    monkeypatch, tmp_path, capsys
):
    client = _install_fake_client(monkeypatch)
    db = str(tmp_path / "issues.db")
    rc = main(["--db", db, "--run-id", "run-issues", "issues", "--project", "acme/app",
               "--timelines", "5", "--cache", str(tmp_path / "cache")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "acme/app: 写入 2 条 issue（其中缺陷报告 1，50.0%）" in out
    assert "时间线补全 1 条" in out
    assert "API 用量：请求 1 次，命中缓存 2 次，剩余配额 4998" in out
    assert client.timeline_calls == [1], "只给已关闭的缺陷报告补 closing_pr"
    with EvidenceStore(db) as store:
        rows = {r["issue_no"]: dict(r) for r in store.conn.execute("SELECT * FROM issue")}
    assert set(rows) == {1, 2}, "列表接口里的 PR 不应作为 issue 入库"
    assert rows[1]["closing_pr"] == 42 and rows[2]["closing_pr"] is None


def test_issues_timeline_rate_limit_stops_at_the_issue(monkeypatch, tmp_path, capsys):
    _install_fake_client(monkeypatch, fail_timeline=True)
    db = str(tmp_path / "issues_rl.db")
    rc = main(["--db", db, "--run-id", "run-issues-rl", "issues", "--project", "acme/app",
               "--timelines", "5", "--cache", str(tmp_path / "cache")])
    assert rc == 0
    captured = capsys.readouterr()
    assert "时间线补全 0 条" in captured.out
    assert "中止于 #1" in captured.err
    with EvidenceStore(db) as store:
        row = store.conn.execute("SELECT closing_pr FROM issue WHERE issue_no = 1").fetchone()
    assert row["closing_pr"] is None


def test_main_returns_3_when_issue_listing_hits_rate_limit(monkeypatch, tmp_path, capsys):
    _install_fake_client(monkeypatch, fail_issues=True)
    rc = main(["--db", str(tmp_path / "rl.db"), "--run-id", "run-rl", "issues",
               "--project", "acme/app", "--cache", str(tmp_path / "cache")])
    assert rc == 3
    assert "配额中止" in capsys.readouterr().err


def test_enrich_fetches_rendered_pages_and_counts_failures(monkeypatch, tmp_path, capsys):
    db = str(tmp_path / "enrich.db")
    with EvidenceStore(db) as store:
        store.issue_records([
            IssueRecord(project="acme/app", issue_no=1, title="Crash", state="open", is_bug=True,
                        opened_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
                        body="```python\nraise ValueError\n```"),
            IssueRecord(project="acme/app", issue_no=2, title="Slow", state="open", is_bug=True,
                        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc), body="no code"),
        ])

    requested: list[str] = []

    class _FakeResponse:
        def __init__(self, text: str) -> None:
            self.text = text

        def raise_for_status(self) -> None:
            return None

    class _FakeSession:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}

        def get(self, url: str, timeout: int = 20):
            requested.append(url)
            if url.endswith("/1"):
                return _FakeResponse(
                    '<div class="highlight highlight-source-python"><pre>x</pre></div>'
                )
            raise requests.HTTPError("404 Client Error")

    monkeypatch.setattr(requests, "Session", _FakeSession)
    rc = main(["--db", db, "--run-id", "run-enrich", "enrich",
               "--project", "acme/app", "--sample", "10"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "acme/app: bs4 补全 1 条，失败 1 条" in captured.out
    assert "#2 抓取失败：HTTPError" in captured.err
    assert requested == [
        "https://github.com/acme/app/issues/1",
        "https://github.com/acme/app/issues/2",
    ]
    with EvidenceStore(db) as store:
        langs = {r["issue_no"]: r["body_langs"]
                 for r in store.conn.execute("SELECT issue_no, body_langs FROM issue")}
    assert langs == {1: "python", 2: None}


def test_run_subcommand_combines_commits_and_issues(monkeypatch, tmp_path, capsys):
    _install_fake_client(monkeypatch)
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "data" / "repos" / "flask"
    _make_repo(repo, n=1)
    db = str(tmp_path / "run.db")
    rc = main(["--db", db, "--run-id", "run-both", "run",
               "--project", "flask", "--max-commits", "10"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "pallets/flask: 写入 1 条提交" in out
    assert "pallets/flask: 写入 2 条 issue" in out
    with EvidenceStore(db) as store:
        counts = store.counts("pallets/flask")
    assert counts["commits"] == 1 and counts["issues"] == 2


def test_rules_without_out_prints_table_to_stdout(capsys):
    assert main(["rules"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("| 规则 | 作用域 | 正则原文 |")
    assert "verb-defect" in out and "\\|" in out


def test_tool_versions_marks_missing_optional_dependency(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "bs4":
            raise ImportError("simulated missing dependency")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    versions = cli._tool_versions()
    assert versions["beautifulsoup4"] == "absent"
    assert "python" in versions and versions["requests"] != "absent"


def test_jsonable_serializes_datetime_dataclass_and_sequences():
    when = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    stats = BugfixStats(total=6, merges=1, non_merge=5, bugfix=2, strict=1, weak_only=1)
    payload = _jsonable({"at": when, "stats": stats, "seq": (when, [1, {"x": when}])})
    assert payload["at"] == when.isoformat()
    assert payload["stats"]["non_merge"] == 5 and payload["stats"]["weak_only"] == 1
    assert payload["seq"][0] == when.isoformat()
    assert payload["seq"][1][1]["x"] == when.isoformat()


PROJECT = "acme/trend"


def _fact(sha: str, month: int, path: str, added: int, bugfix: bool) -> CommitFact:
    return CommitFact(
        sha=sha, project=PROJECT, author="alice",
        ts=datetime(2026, month, 15, 12, 0, tzinfo=timezone.utc),
        message="Fix crash in parser" if bugfix else "Add module",
        is_bugfix=bugfix, added=added, deleted=0,
        files=((path, added, 0),), bugfix_strong=bugfix,
    )


def test_metrics_markdown_renders_churn_comparison_recurring_and_coupling(
    tmp_path, capsys
):
    db = str(tmp_path / "trend.db")
    facts = [_fact(f"h1{i}", month, "pkg/hot1.py", 100, True)
             for i, month in enumerate((1, 2, 3, 4))]
    facts += [_fact("h20", 1, "pkg/hot2.py", 80, False),
              _fact("h21", 2, "pkg/hot2.py", 80, True),
              _fact("h22", 3, "pkg/hot2.py", 80, True)]
    facts += [_fact("c10", 1, "pkg/cold1.py", 2, False),
              _fact("c11", 2, "pkg/cold1.py", 2, False),
              _fact("c12", 3, "pkg/cold1.py", 2, True)]
    facts += [_fact("c20", 1, "pkg/cold2.py", 1, False),
              _fact("c21", 2, "pkg/cold2.py", 1, True),
              _fact("c22", 3, "pkg/cold2.py", 1, False)]
    with EvidenceStore(db) as store:
        assert store.commit_facts(facts) == len(facts)

    assert main(["--db", db, "--run-id", "run-trend", "metrics", "--project", PROJECT]) == 0
    out = capsys.readouterr().out
    # 高 churn 组 6/7，低 churn 组 2/6，倍数 = (6/7)/(1/3) ≈ 2.57
    assert "**churn 与缺陷密度**" in out
    assert "倍数 2.57×" in out
    assert "**反复出问题的文件（缺陷修复跨 ≥3 个月）**" in out
    assert "| `pkg/hot1.py` | 4 | 4 | 2026-01-15 | 2026-04-15 | 1 |" in out
    assert "**一级目录巴士因子**" in out
    assert "| `pkg` | 13 | 1 | 100% |" in out
