"""M1 命令行入口：`python -m evominer.mining <子命令>`。

设计约束：
- **幂等**：所有写入都是 upsert，重跑同一命令不会产生重复数据。全组会反复重跑。
- **分批提交**：每 500 条 commit 写一次库。一次事务塞 6500 条会把内存和锁时间都顶上去，
  中途 Ctrl-C 还会整批丢失。
- **配额可见**：每次联网操作结束都打印 `spent / from_cache / remaining`，
  不然没人知道自己为什么"卡住了"。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..store import EvidenceStore
from ..types import IssueRecord
from . import metrics
from .bugfix import rule_manifest
from .gitlog import GitError, count_commits, head_sha, scan_history
from .github_api import (
    GitHubClient,
    RateLimitError,
    build_issue_records,
    closing_pr_from_events,
)
from .renames import DEFAULT_MIN_SCORE, scan_renames

BATCH = 500
DEFAULT_DB = "data/evidence.db"

PROJECTS = {
    "flask": {"repo": "pallets/flask", "url": "https://github.com/pallets/flask.git"},
    "requests": {"repo": "psf/requests", "url": "https://github.com/psf/requests.git"},
    "jinja": {"repo": "pallets/jinja", "url": "https://github.com/pallets/jinja.git"},
}


def _resolve_project(name: str) -> tuple[str, str]:
    """接受 `flask` 短名或 `pallets/flask` 全名，返回 (owner/repo, 目录名)。"""
    if name in PROJECTS:
        meta = PROJECTS[name]
        return meta["repo"], name
    for key, meta in PROJECTS.items():
        if meta["repo"] == name:
            return name, key
    if "/" in name:
        return name, name.split("/", 1)[1]
    raise SystemExit(f"未知项目 {name!r}；可用：{', '.join(PROJECTS)} 或 owner/repo")


def _tool_versions() -> dict[str, str]:
    out: dict[str, str] = {"python": sys.version.split()[0]}
    for mod, name in (("requests", "requests"), ("bs4", "beautifulsoup4"),
                      ("git", "GitPython"), ("coverage", "coverage")):
        try:
            m = __import__(mod)
            out[name] = getattr(m, "__version__", "?")
        except Exception:
            out[name] = "absent"
    return out


def cmd_commits(args: argparse.Namespace) -> int:
    full, _ = _resolve_project(args.project)
    repo_dir = Path(args.repo)
    if not repo_dir.exists():
        raise SystemExit(f"{repo_dir} 不存在，先跑 clone 子命令")

    with EvidenceStore(args.db) as store:
        store.start_run(args.run_id, tool_versions=_tool_versions(), notes=f"commits {full}")
        batch: list = []
        total = 0
        anomalies: dict[str, list[str]] = {}

        def note(kind: str, detail: str) -> None:
            anomalies.setdefault(kind, []).append(detail)

        for fact in scan_history(repo_dir, full, max_commits=args.max_commits,
                                 since=args.since, on_anomaly=note):
            batch.append(fact)
            if len(batch) >= BATCH:
                total += store.commit_facts(batch)
                print(f"  … 已写入 {total}", file=sys.stderr)
                batch = []
        if batch:
            total += store.commit_facts(batch)

        edges, updated = _apply_renames(store, full, repo_dir,
                                        max_commits=args.max_commits, since=args.since)
        print(f"  重命名边 {edges} 条，写回 renamed_from {updated} 行"
              f"（归并后 churn 才对齐当前路径，见 mining/renames.py）")
        if updated < edges:
            print(f"  ⚠ {edges - updated} 条边没匹配到 commit_file 行，其 churn 不会被归并",
                  file=sys.stderr)

        stats = metrics.bugfix_stats(store, full)
        print(f"{full}: 写入 {total} 条提交（HEAD {head_sha(repo_dir)[:8]}，共 {count_commits(repo_dir)}）")
        print(f"  非合并 {stats.non_merge}，缺陷修复 {stats.bugfix} ({stats.ratio:.1%})，"
              f"仅强规则 {stats.strict} ({stats.strict_ratio:.1%})，弱规则补 {stats.weak_only}")
        for kind, details in anomalies.items():
            print(f"  数据异常 {kind}: {len(details)} 条，例 {details[0]}"
                  "（已按墙上时间记为 UTC，详见 stderr）", file=sys.stderr)
            for d in details[1:5]:
                print(f"    {d}", file=sys.stderr)
        store.finish_run(args.run_id)
    return 0


def _apply_renames(store, full: str, repo_dir: Path, *, max_commits: int | None = None,
                   since: str | None = None,
                   min_score: int = DEFAULT_MIN_SCORE) -> tuple[int, int]:
    """采集重命名边并写回 `renamed_from`，返回 (边数, 实际更新行数)。

    过滤参数必须与本次 `scan_history` 完全一致，否则边会指向没被采集的提交，
    UPDATE 命中不到任何行——两个数的差值就是静默丢掉的边，必须打出来。

    刻意**不**做成独立的 `renames` 子命令：M1 的 CLI 表面是 M4 在
    `tests/test_interface_contract.py::test_mining_cli_surface_matches_docs` 里
    按 `docs/接口约定.md` 冻结的，加子命令就得连带改那份测试，而它还在未合并的
    PR #25 里，两边同时改必然冲突。挂到 `commits` 下面既拿到了同样的效果
    （重扫是幂等 upsert，jinja 2949 条提交 1~2 秒），也不动冻结接口。
    """
    edges = scan_renames(repo_dir, max_commits=max_commits, since=since, min_score=min_score)
    return len(edges), store.set_renamed_from(full, edges)


def cmd_issues(args: argparse.Namespace) -> int:
    full, _ = _resolve_project(args.project)
    client = GitHubClient(token=args.token, cache_dir=args.cache, budget=args.budget)
    raws = list(client.issues(full, state="all", max_issues=args.max_issues,
                              labels=args.labels or None))
    records = build_issue_records(full, raws)

    with EvidenceStore(args.db) as store:
        store.start_run(args.run_id, tool_versions=_tool_versions(), notes=f"issues {full}")
        n = store.issue_records(records)
        bug = sum(1 for r in records if r.is_bug)

        if args.timelines:
            done = _attach_closing_prs(client, store, full, records, args.timelines)
            print(f"  时间线补全 {done} 条（每条 1 次 API 请求，未认证时很贵）")

        print(f"{full}: 写入 {n} 条 issue（其中缺陷报告 {bug}，{bug / n:.1%}）" if n else f"{full}: 无 issue")
        print(f"  API 用量：请求 {client.spent} 次，命中缓存 {client.from_cache} 次，"
              f"剩余配额 {client.rate['remaining']}")
        store.finish_run(args.run_id)
    return 0


def _attach_closing_prs(client: GitHubClient, store: EvidenceStore, project: str,
                        records: list[IssueRecord], limit: int) -> int:
    """只给"已关闭的缺陷报告"补 closing_pr —— 未认证配额下必须挑样本。"""
    targets = [r for r in records if r.is_bug and r.state == "closed"][-limit:]
    done = 0
    for r in targets:
        try:
            events = client.timeline(project, r.issue_no)
        except RateLimitError as exc:
            print(f"  中止于 #{r.issue_no}：{exc}", file=sys.stderr)
            break
        pr = closing_pr_from_events(events)
        with store.conn:
            store.conn.execute(
                "UPDATE issue SET closing_pr = ? WHERE project = ? AND issue_no = ?",
                (pr, project, r.issue_no),
            )
        done += 1
    return done


def cmd_enrich(args: argparse.Namespace) -> int:
    """用 beautifulsoup4 解析 issue 页面渲染结果，补 body_langs。"""
    import requests

    from .html_enrich import issue_page_url, report_shape

    full, _ = _resolve_project(args.project)
    session = requests.Session()
    session.headers["User-Agent"] = "evominer/0.1 (course project)"

    with EvidenceStore(args.db) as store:
        rows = store.conn.execute(
            """
            SELECT issue_no, body FROM issue
            WHERE project = ? AND (body_langs IS NULL OR body_langs = '')
            ORDER BY opened_at DESC LIMIT ?
            """,
            (full, args.sample),
        ).fetchall()
        if not rows:
            print("没有待补全的 issue（可能全部已解析，或还没跑 issues 子命令）")
            return 0

        ok = failed = 0
        for row in rows:
            url = issue_page_url(full, row["issue_no"])
            try:
                resp = session.get(url, timeout=20)
                resp.raise_for_status()
            except Exception as exc:
                failed += 1
                print(f"  #{row['issue_no']} 抓取失败：{type(exc).__name__}", file=sys.stderr)
                continue
            shape = report_shape(resp.text, row["body"] or "")
            store.set_issue_body_langs(full, row["issue_no"], shape.langs)
            ok += 1
        print(f"{full}: bs4 补全 {ok} 条，失败 {failed} 条")
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    full, _ = _resolve_project(args.project)
    with EvidenceStore(args.db) as store:
        data = metrics.collect(store, full)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps(_jsonable(data), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON → {args.json}")
    print(_markdown(data))
    if args.md:
        Path(args.md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md).write_text(_markdown(data), encoding="utf-8")
        print(f"Markdown → {args.md}")
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    """导出判定规则表，报告附录直接引用，避免文档与代码漂移。"""
    lines = ["| 规则 | 作用域 | 正则原文 |", "|---|---|---|"]
    for name, pattern, scope in rule_manifest():
        # 反斜杠不能出现在 f-string 的表达式里：Python 3.12 (PEP 701) 才放开这条
        # 限制，3.11 直接 SyntaxError，连带整个测试模块收集失败（CI 实测过）。
        escaped = pattern.replace("|", "\\|")
        lines.append(f"| `{name}` | {scope} | `{escaped}` |")
    out = "\n".join(lines)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(out + "\n", encoding="utf-8")
        print(f"规则表 → {args.out}")
    else:
        print(out)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    full, key = _resolve_project(args.project)
    dest = Path("data/repos") / key
    ns_c = argparse.Namespace(project=full, repo=str(dest), max_commits=args.max_commits,
                              since=None, db=args.db, run_id=args.run_id)
    cmd_commits(ns_c)
    ns_i = argparse.Namespace(project=full, max_issues=args.max_issues, labels=None,
                              timelines=args.timelines, db=args.db, run_id=args.run_id,
                              token=None, cache="data/cache", budget=args.budget)
    cmd_issues(ns_i)
    return 0


def _jsonable(obj):
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (datetime,)):
        return obj.isoformat()
    if hasattr(obj, "__dataclass_fields__"):
        return _jsonable(obj.__dict__)
    return obj


def _markdown(data: dict) -> str:
    b = data["bugfix"]
    iss = data["issues"]
    out = [f"## {data['project']}\n"]
    out.append("| 指标 | 值 |\n|---|---|")
    out.append(f"| 非合并提交 | {b['non_merge']} |")
    out.append(f"| 缺陷修复提交（宽松口径） | {b['bugfix']} ({b['ratio']:.1%}) |")
    out.append(f"| 缺陷修复提交（仅强规则） | {b['strict']} ({b['strict_ratio']:.1%}) |")
    out.append(f"| 其中仅靠裸 fix 弱规则 | {b['weak_only']} |")
    out.append(f"| issue 总数 | {iss['total']} |")
    out.append(f"| 缺陷报告 | {iss['bug_reports']} ({iss['bug_share']:.1%}) |")
    p50 = iss["lifetime_p50"]
    out.append(f"| issue 存活天数中位数 | {p50:.1f} |" if p50 is not None else "| issue 存活天数中位数 | 无已关闭样本 |")
    bp50 = iss["bug_lifetime_p50"]
    out.append(f"| 缺陷报告存活天数中位数 | {bp50:.1f} |" if bp50 is not None
               else "| 缺陷报告存活天数中位数 | 无样本 |")

    corr = data["churn_vs_bugfix"]
    if corr.get("available"):
        ratio = f"{corr['ratio']:.2f}×" if corr["ratio"] else "n/a"
        out.append(f"\n**churn 与缺陷密度**：高 churn 文件缺陷修复占比 "
                   f"{corr['high_bugfix_share']:.1%}（{corr['high_churn_files']} 个文件） vs "
                   f"低 churn {corr['low_bugfix_share']:.1%}，倍数 {ratio}")

    if data["recurring"]:
        out.append("\n**反复出问题的文件（缺陷修复跨 ≥3 个月）**\n")
        out.append("| 文件 | 缺陷提交 | 跨越月份 | 首次 | 末次 | 修复者数 |")
        out.append("|---|---|---|---|---|---|")
        for r in data["recurring"][:10]:
            out.append(f"| `{r['path']}` | {r['bugfix_commits']} | {r['months']} "
                       f"| {r['first_bug']} | {r['last_bug']} | {r['fixers']} |")

    if data["coupling"]:
        out.append("\n**一级目录巴士因子**\n")
        out.append("| 目录 | 提交 | 作者数 | 主力作者占比 |")
        out.append("|---|---|---|---|")
        for r in data["coupling"][:8]:
            out.append(f"| `{r['module']}` | {r['commits']} | {r['authors']} | {r['top_author_share']:.0%} |")
    return "\n".join(out) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m evominer.mining",
                                 description="EvoMiner M1 演化挖掘子系统")
    ap.add_argument("--db", default=DEFAULT_DB, help=f"存证库路径（默认 {DEFAULT_DB}）")
    ap.add_argument("--run-id", default=None, help="分析批次号，默认按时间生成")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("commits", help="扫描本地克隆的 git 历史写入 commit 事实（含重命名边）")
    c.add_argument("--project", required=True)
    c.add_argument("--repo", required=True, help="本地克隆目录，如 data/repos/jinja")
    c.add_argument("--max-commits", type=int, default=None)
    c.add_argument("--since", default=None, help="git --since 表达式，如 2023-01-01")
    c.set_defaults(func=cmd_commits)

    i = sub.add_parser("issues", help="通过 GitHub REST 采集 issue")
    i.add_argument("--project", required=True)
    # 上限统计的是 API 返回的原始条数（含 PR），入库数会更少：jinja 抓 600 条
    # 原始记录里只有 322 条是真正的 issue。写成"入库条数"会让人以为漏抓了。
    i.add_argument("--max-issues", type=int, default=500,
                   help="最多抓取多少条原始 issue（含 PR，入库数会更少）")
    i.add_argument("--labels", default=None, help="按标签过滤，如 bug")
    i.add_argument("--timelines", type=int, default=0, help="为最近 N 条已关闭缺陷补 closing_pr")
    i.add_argument("--token", default=None, help="留空则读环境变量 GITHUB_TOKEN")
    i.add_argument("--cache", default="data/cache")
    i.add_argument("--budget", type=int, default=None, help="本次最多发多少次请求")
    i.set_defaults(func=cmd_issues)

    e = sub.add_parser("enrich", help="用 bs4 解析 issue 页面补代码块语言")
    e.add_argument("--project", required=True)
    e.add_argument("--sample", type=int, default=40)
    e.set_defaults(func=cmd_enrich)

    m = sub.add_parser("metrics", help="计算演化指标")
    m.add_argument("--project", required=True)
    m.add_argument("--json", default=None)
    m.add_argument("--md", default=None)
    m.set_defaults(func=cmd_metrics)

    r = sub.add_parser("rules", help="导出缺陷修复判定规则表（报告附录用）")
    r.add_argument("--out", default=None)
    r.set_defaults(func=cmd_rules)

    a = sub.add_parser("run", help="commits + issues 一把跑完")
    a.add_argument("--project", required=True)
    a.add_argument("--max-commits", type=int, default=None)
    a.add_argument("--max-issues", type=int, default=500)
    a.add_argument("--timelines", type=int, default=0)
    a.add_argument("--budget", type=int, default=None)
    a.set_defaults(func=cmd_run)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not getattr(args, "run_id", None):
        args.run_id = datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")
    print(f"run_id={args.run_id} db={args.db}", file=sys.stderr)
    try:
        return args.func(args)
    except GitError as exc:
        print(f"git 错误：{exc}", file=sys.stderr)
        return 2
    except RateLimitError as exc:
        print(f"配额中止：{exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
