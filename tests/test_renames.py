"""重命名归并测试。

覆盖三类容易写错的情况：链式改名（a→b→c）、来回改名成环（jinja 的
`src/jinja/x ↔ src/jinja2/x` 就有正反两条边）、以及临时别名表跨项目串味。
断言的都是具体 churn 数值，不是"不报错"。
"""

import argparse
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from evominer.mining.gitlog import GitError, repo_is_valid
from evominer.mining.renames import RenameEdge, _parse_name_status, scan_renames
from evominer.store import EvidenceStore
from evominer.types import CommitFact

_T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _fact(sha: str, files, *, day: int = 0, project: str = "demo") -> CommitFact:
    """sha 用重复凑满 40 位（多字符前缀如 "a1" 也截到 40），便于测试里一眼认出是哪条提交。"""
    return CommitFact(
        sha=(sha * 40)[:40], project=project, author="dev <d@e>", ts=_T0 + timedelta(days=day),
        message="fix: something", is_bugfix=True, added=1, deleted=1, files=tuple(files),
    )


@pytest.fixture
def store(tmp_path):
    with EvidenceStore(tmp_path / "evidence.db") as s:
        yield s


# ---------- 输出解析 ----------

def test_parse_name_status_basic():
    raw = (
        "@aaaaaaaa\n"
        "R100\told/a.py\tnew/a.py\n"
        "\n"
        "@bbbbbbbb\n"
        "R067\tx.py\ty.py\n"
    )
    assert _parse_name_status(raw) == [
        RenameEdge(sha="aaaaaaaa", old="old/a.py", new="new/a.py", score=100),
        RenameEdge(sha="bbbbbbbb", old="x.py", new="y.py", score=67),
    ]


def test_parse_name_status_skips_malformed_lines():
    raw = (
        "@cccccccc\n"
        "R100\tgood.py\tfine.py\n"      # 正常
        "R\t\t\n"                          # 空列
        "A100\tadded.py\n"                 # 两列，且不是 R
        "R100\ta.py\tb.py\tc.py\n"         # 四列：路径里含制表符，宁可漏也不切错
        "Rabc\ta.py\tb.py\n"               # 相似度不是数字
        "R100\tsame.py\tsame.py\n"         # 新旧相同
        "R100\t\t\n"                       # 空路径
        "R050\tkeep1.py\tkeep2.py\n"       # 正常
    )
    assert [(e.old, e.new) for e in _parse_name_status(raw)] == [
        ("good.py", "fine.py"), ("keep1.py", "keep2.py"),
    ]


def test_parse_name_status_ignores_lines_before_first_commit_marker():
    # 没有提交标记就打头的 R 行属于上一条提交的残留，sha 未知时必须丢掉
    assert _parse_name_status("R100\ta.py\tb.py\n@dddddddd\n") == []


def test_parse_name_status_does_not_mistake_path_for_commit_marker():
    # 路径恰好长得像 @<hex> 时不能被当成提交边界（真实 rename 行有制表符，不会误判）
    raw = "@eeeeeeee\nR100\t@deadbeef\treal.py\n"
    edges = _parse_name_status(raw)
    assert len(edges) == 1 and edges[0].old == "@deadbeef"


# ---------- 真实 git 调用 ----------

def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo)] + list(args),
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture()
def renamed_repo(tmp_path: Path) -> Path:
    """a.py → b.py → c.py 两次改名，外加一次来回改名制造环。

    每次提交都显式设定 author date（`scan_history` 取的是 `%aI`），否则 fixture
    在同一秒内建完，`path_aliases` 的代表元只能靠字典序兜底，测不出真实语义。
    最后追加一次只改 c.py 的提交，让 c.py 的 last_ts 严格大于 b.py。
    """
    repo = tmp_path / "ren"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@e")
    body = "\n".join(f"line {i}" for i in range(40)) + "\n"

    def commit(day: int, msg: str) -> None:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", msg, "--date", f"2026-01-{day:02d}T00:00:00+00:00")

    (repo / "a.py").write_text(body, encoding="utf-8")
    commit(1, "add a")

    _git(repo, "mv", "a.py", "b.py")
    commit(2, "rename a->b")

    _git(repo, "mv", "b.py", "c.py")
    commit(3, "rename b->c")

    # 来回改名：c→b 再 b→c，制造 a↔b 式的环
    _git(repo, "mv", "c.py", "b.py")
    commit(4, "rename c->b")
    _git(repo, "mv", "b.py", "c.py")
    commit(5, "rename b->c again")

    (repo / "c.py").write_text(body + "tail\n", encoding="utf-8")
    commit(6, "touch c after the final rename")
    return repo


def test_scan_renames_finds_real_edges(renamed_repo: Path):
    edges = scan_renames(renamed_repo)
    # git log 按新到旧输出：b→c(第5次提交) / c→b(第4) / b→c(第3) / a→b(第2)
    assert [(e.old, e.new) for e in edges] == [
        ("b.py", "c.py"), ("c.py", "b.py"), ("b.py", "c.py"), ("a.py", "b.py"),
    ]
    assert all(e.score >= 50 for e in edges)
    assert all(len(e.sha) == 40 for e in edges)


def test_scan_renames_rejects_non_repo(tmp_path: Path):
    with pytest.raises(GitError):
        scan_renames(tmp_path)


def test_scan_renames_validates_min_score(renamed_repo: Path):
    with pytest.raises(ValueError):
        scan_renames(renamed_repo, min_score=101)


def test_scan_renames_respects_max_commits(renamed_repo: Path):
    assert len(scan_renames(renamed_repo, max_commits=1)) == 1


def test_scan_renames_passes_since_and_author_filters(renamed_repo: Path):
    """过滤参数必须与 scan_history 一致，否则边会指向未入库的提交。"""
    total = len(scan_renames(renamed_repo))
    assert total == 4
    # fixture 的提交都在 2026-01，把窗口推到之后就该一条边都没有
    assert scan_renames(renamed_repo, since="2027-01-01") == []
    assert len(scan_renames(renamed_repo, since="2026-01-01")) == total
    # author 是子串匹配；fixture 的作者名是 "t"
    assert len(scan_renames(renamed_repo, author="t")) == total
    assert scan_renames(renamed_repo, author="nobody-here") == []


# ---------- 写回 renamed_from ----------

def test_set_renamed_from_updates_matching_rows_only(store):
    store.commit_facts([
        _fact("a", [("old.py", 5, 5)], day=0),
        _fact("b", [("new.py", 3, 3)], day=1),
    ])
    edges = [
        RenameEdge(sha="b" * 40, old="old.py", new="new.py", score=100),
        RenameEdge(sha="f" * 40, old="x.py", new="y.py", score=100),   # 提交未入库
    ]
    assert store.set_renamed_from("demo", edges) == 1
    row = store.conn.execute(
        "SELECT renamed_from FROM commit_file WHERE path='new.py'").fetchone()
    assert row["renamed_from"] == "old.py"


def test_set_renamed_from_is_idempotent_and_scoped_by_project(store):
    store.commit_facts([
        _fact("a", [("old.py", 5, 5)], day=0, project="demo"),
        _fact("b", [("new.py", 3, 3)], day=1, project="demo"),
        _fact("a", [("old.py", 5, 5)], day=0, project="other"),
        _fact("b", [("new.py", 3, 3)], day=1, project="other"),
    ])
    edge = [RenameEdge(sha="b" * 40, old="old.py", new="new.py", score=100)]
    assert store.set_renamed_from("demo", edge) == 1
    assert store.set_renamed_from("demo", edge) == 1        # 重跑不翻倍
    # other 项目没写边，别名表里不该出现它
    assert store.path_aliases("other") == {}
    assert store.set_renamed_from("demo", []) == 0


# ---------- 别名归并 ----------

def test_path_aliases_resolves_chain_to_newest(store):
    store.commit_facts([
        _fact("a", [("v1.py", 10, 0)], day=0),
        _fact("b", [("v2.py", 10, 10, "v1.py")], day=1),
        _fact("c", [("v3.py", 10, 10, "v2.py")], day=2),
    ])
    assert store.path_aliases("demo") == {"v1.py": "v3.py", "v2.py": "v3.py"}


def test_path_aliases_breaks_cycle_deterministically(store):
    """来回改名成环：代表元取最近提交更新的那个，与边的读入顺序无关。"""
    store.commit_facts([
        _fact("a", [("a.py", 10, 0)], day=0),
        _fact("b", [("b.py", 10, 10, "a.py")], day=1),
        _fact("c", [("a.py", 10, 10, "b.py")], day=2),   # 改回去，形成 a↔b 环
    ])
    alias = store.path_aliases("demo")
    assert set(alias) | set(alias.values()) == {"a.py", "b.py"}
    # a.py 最近提交在第 2 天，b.py 在第 1 天 → 代表元必须是 a.py
    assert alias == {"b.py": "a.py"}


def test_path_aliases_empty_without_edges(store):
    store.commit_facts([_fact("a", [("plain.py", 10, 0)], day=0)])
    assert store.path_aliases("demo") == {}
    assert store.prepare_path_alias("demo") is False


def test_hotspots_folds_churn_onto_current_path(store):
    store.commit_facts([
        _fact("a", [("old.py", 50, 50)], day=0),                 # churn 100
        _fact("b", [("new.py", 10, 10, "old.py")], day=1),       # churn 20
        _fact("c", [("untouched.py", 1, 1)], day=2),
    ])
    assert store.hotspots("demo", fold_renames=False) == [
        ("old.py", 100), ("new.py", 20), ("untouched.py", 2),
    ]
    assert store.hotspots("demo") == [("new.py", 120), ("untouched.py", 2)]


def test_hotspots_alias_does_not_leak_across_projects(store):
    store.commit_facts([
        _fact("a", [("old.py", 50, 50)], day=0, project="demo"),
        _fact("b", [("new.py", 10, 10, "old.py")], day=1, project="demo"),
        # other 项目里恰好也有同名的 old.py / new.py，但没有重命名边
        _fact("a", [("old.py", 7, 7)], day=0, project="other"),
        _fact("b", [("new.py", 3, 3)], day=1, project="other"),
    ])
    store.prepare_path_alias("demo")
    assert store.hotspots("other", fold_renames=False) == [("old.py", 14), ("new.py", 6)]
    # 关键：即使 temp 表里装着 demo 的别名，other 的 hotspots 也不能被归并
    assert store.hotspots("other") == [("old.py", 14), ("new.py", 6)]


def test_fold_renames_default_matches_explicit_true(store):
    store.commit_facts([
        _fact("a", [("old.py", 50, 50)], day=0),
        _fact("b", [("new.py", 10, 10, "old.py")], day=1),
    ])
    assert store.hotspots("demo") == store.hotspots("demo", fold_renames=True)


# ---------- metrics 四个 churn 指标 ----------

def test_metrics_churn_functions_accept_fold_renames(store):
    from evominer.mining import metrics

    store.commit_facts([
        _fact("a", [("pkg/old.py", 300, 300)], day=0),
        _fact("b", [("pkg/new.py", 10, 10, "pkg/old.py")], day=1),
        _fact("c", [("pkg/other.py", 20, 20)], day=2),
    ])
    folded = {r["path"]: r["churn"] for r in metrics.hotspot_table(store, "demo", top_n=10)}
    raw = {r["path"]: r["churn"]
           for r in metrics.hotspot_table(store, "demo", top_n=10, fold_renames=False)}
    assert folded == {"pkg/new.py": 620, "pkg/other.py": 40}
    assert raw == {"pkg/old.py": 600, "pkg/other.py": 40, "pkg/new.py": 20}

    ages = {r["path"]: r for r in metrics.code_age(store, "demo", top_n=10)}
    # 归并后 first_ts 回到文件真实诞生时间（第 0 天），而不是改名那天
    assert ages["pkg/new.py"]["age_days"] == 1.0

    assert "pkg/new.py" in {r["path"] for r in
                            metrics.recurring_files(store, "demo", min_months=1, min_bugs=1)}


def test_correlation_loses_the_hottest_file_without_folding(store):
    """不归并时 churn 最高的文件会整个从相关性分析里消失。

    A 被改名切成 A_old(2 次提交) + A_new(1 次提交)，两段都过不了
    `HAVING commits >= 3`，于是样本只剩 B/C/D 三个文件，低于函数要求的 4 个，
    直接返回 available=False —— 报告第 6 章的核心结论会变成"样本不足"。
    """
    from evominer.mining import metrics

    facts = [
        _fact("a1", [("A_old.py", 500, 500)], day=0),
        _fact("a2", [("A_old.py", 500, 500)], day=1),
        _fact("a3", [("A_new.py", 500, 500, "A_old.py")], day=2),
    ]
    for tag, name in (("b", "B.py"), ("c", "C.py"), ("d", "D.py")):
        for j in range(3):
            facts.append(_fact(f"{tag}{j}", [(name, 5, 5)], day=10 + j))
    store.commit_facts(facts)

    folded = metrics.hotspot_vs_bugfix_correlation(store, "demo", top_n=2)
    raw = metrics.hotspot_vs_bugfix_correlation(store, "demo", top_n=2, fold_renames=False)

    assert folded["available"] is True
    assert folded["high_churn_files"] == 2          # A_new + B
    assert raw["available"] is False
    assert raw["reason"] == "样本文件不足"


# ---------- CLI ----------

def test_commits_subcommand_auto_applies_renames(tmp_path, renamed_repo, capsys):
    """`commits` 扫完历史要自动补采重命名边，否则 churn 口径默认就是错的。"""
    from evominer.mining.cli import main

    db = str(tmp_path / "cli.db")
    assert main(["--db", db, "commits", "--project", "acme/ren",
                 "--repo", str(renamed_repo)]) == 0
    out = capsys.readouterr().out
    assert "重命名边 4 条，写回 renamed_from 4 行" in out

    with EvidenceStore(db) as store:
        assert store.path_aliases("acme/ren") == {"a.py": "c.py", "b.py": "c.py"}
        raw = store.hotspots("acme/ren", fold_renames=False)
        folded = store.hotspots("acme/ren")
        # 三条历史路径归并成一条，churn 守恒
        assert {p for p, _ in raw} == {"a.py", "b.py", "c.py"}
        assert [p for p, _ in folded] == ["c.py"]
        assert folded[0][1] == sum(c for _, c in raw)


def test_commits_rerun_is_idempotent_for_renames(tmp_path, renamed_repo, capsys):
    """重跑 `commits` 不能让重命名边翻倍，也不能改动冻结的 CLI 表面。"""
    from evominer.mining.cli import build_parser, main

    db = str(tmp_path / "cli2.db")
    argv = ["--db", db, "commits", "--project", "acme/ren", "--repo", str(renamed_repo)]
    main(argv)
    capsys.readouterr()
    main(argv)
    out = capsys.readouterr().out
    assert "重命名边 4 条，写回 renamed_from 4 行" in out

    with EvidenceStore(db) as store:
        assert store.path_aliases("acme/ren") == {"a.py": "c.py", "b.py": "c.py"}
        raw = store.hotspots("acme/ren", fold_renames=False)
        folded = store.hotspots("acme/ren")
        assert [p for p, _ in folded] == ["c.py"]
        assert folded[0][1] == sum(c for _, c in raw)

    # M4 的 test_interface_contract 冻结了 M1 的子命令集合；这次改动不得触碰它
    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert set(sub.choices) == {"commits", "issues", "enrich", "metrics", "rules", "run"}


# ---------- 真实仓库回归 ----------

_REAL = Path(__file__).resolve().parents[1] / "data" / "repos" / "jinja"


@pytest.mark.skipif(not repo_is_valid(_REAL), reason="本地未克隆 jinja")
def test_real_jinja_folds_compiler_py_and_drops_dead_paths(tmp_path):
    """jinja 回归：compiler.py 有四条历史路径，归并后必须合成一条且是榜首。

    归并前实测：jinja2/compiler.py 8181（死路径）、src/jinja2/compiler.py 8062、
    src/jinja/compiler.py 3696、jinja2-compat/src/jinja2/compiler.py 6。
    """
    db = tmp_path / "evidence.db"
    edges = scan_renames(_REAL)
    assert len(edges) > 100

    with EvidenceStore(db) as store:
        from evominer.mining.gitlog import scan_history
        store.commit_facts(list(scan_history(_REAL, "pallets/jinja")))
        updated = store.set_renamed_from("pallets/jinja", edges)
        # 边必须全部命中：scan_renames 与 scan_history 用的是同一套过滤参数
        assert updated == len(edges)

        raw = dict(store.hotspots("pallets/jinja", top_n=200, fold_renames=False))
        folded = dict(store.hotspots("pallets/jinja", top_n=200))

        aliases = {"jinja2/compiler.py", "src/jinja/compiler.py",
                   "jinja2-compat/src/jinja2/compiler.py"}
        expected = raw["src/jinja2/compiler.py"] + sum(raw.get(a, 0) for a in aliases)
        assert folded["src/jinja2/compiler.py"] == expected
        # M2 按当前路径查 churn，归并前只能拿到 8062（真实值的 40%）
        assert folded["src/jinja2/compiler.py"] > 2 * raw["src/jinja2/compiler.py"]

        # 归并后 compiler.py 的历史别名不再单独占位
        for dead in aliases:
            assert dead not in folded

        # 归并只能消掉"被改名"的死路径。被彻底删除的文件没有出边，它们的 churn 是
        # 真实历史、不该被塞给任何现存文件，所以留在榜上是对的。断言数量严格下降。
        #
        # 注意归并后的集合**不是**归并前的子集：`jinja/translators/python.py` 归并后
        # 变成 `jinja2/translators/python.py`（Jinja1→Jinja2 包改名的正确结果），
        # 而后者同样是已删除文件，所以两个名字都在死路径集合里出现过。
        head_paths = set(_git(_REAL, "ls-tree", "-r", "--name-only", "HEAD").split("\n"))
        before = {p for p, _ in store.hotspots("pallets/jinja", top_n=20,
                                               fold_renames=False) if p not in head_paths}
        after = {p for p, _ in store.hotspots("pallets/jinja", top_n=20) if p not in head_paths}
        assert len(before) == 10
        assert after == {"jinja2/translators/python.py", "jinja/parser.py"}
        # 归并后榜首必须是当前工作树里真实存在的文件
        assert store.hotspots("pallets/jinja", top_n=1)[0][0] in head_paths
