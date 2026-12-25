"""演化指标：全部基于 `evidence.db` 的 SQL 聚合，不重新读 git。

分成 SQL 与 Python 两部分的原则：能一条 GROUP BY 算清的走 SQL（快、可复现），
分位数这种 SQLite 写起来既慢又难读的取回列表后在 Python 里算。

## 时间桶

`ts` 存的是 UTC epoch 秒，所以月份桶用 `strftime('%Y-%m', ts, 'unixepoch')`。
若直接对 `ts_iso` 做子串截断，跨时区提交会把月末的提交错分到下个月。

## 一级目录

作者-模块耦合按**一级目录**统计（`src/flask/**` → `src`）。用完整文件路径会把
耦合度稀释成 1，用包名又要解析 setup/pyproject；一级目录在三个目标项目上都能
区分出 `src` / `tests` / `docs` / `examples`，够用且不需要额外配置。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..store import ALIAS_JOIN_SQL, CANON_PATH_SQL

# 生产 Python 源码过滤。实测发现 CHANGES / setup.py 会占据"反复出问题的文件"榜首
# —— 变更日志里满是 "Fix bug X" 字样，按文件聚合时它们不是缺陷载体而是修复说明，
# 会让第 6 章的热点结论完全失真。因此这几个指标默认只看生产 .py 源码。
#
# 必须用 GLOB 而不是 LIKE：LIKE 里 "_" 是单字符通配符，且反斜杠在没有 ESCAPE 子句时
# 不是转义符 —— 写成 LIKE 'test\_%' 实际匹配不到 test_requests.py（实测它就漏进了榜首）。
# GLOB 中 "_" 是字面量、"*" 是通配符，语义正好是我们想要的。
_CODE_SQL = ("cf.path GLOB '*.py' AND cf.path NOT GLOB 'tests/*' "
             "AND cf.path NOT GLOB '*/tests/*' AND cf.path NOT GLOB 'test_*' "
             "AND cf.path NOT GLOB 'docs/*' AND cf.path NOT GLOB 'examples/*'")


def _month(col: str) -> str:
    """按 UTC epoch 列生成月份桶表达式。调用方负责传对别名（如 `c.ts`）。"""
    return f"strftime('%Y-%m', {col}, 'unixepoch')"


_TOPDIR = "CASE WHEN instr(path,'/')>0 THEN substr(path,1,instr(path,'/')-1) ELSE path END"


def _churn_path(store, project: str, fold_renames: bool) -> tuple[str, str]:
    """返回 churn 类查询要用的 (路径表达式, 需要补的 JOIN 片段)。

    `fold_renames=True` 时先把重命名前后的路径归并到当前路径（映射由
    `EvidenceStore.prepare_path_alias` 装进 temp.path_alias），否则按历史路径切碎。
    四个 churn 指标共用这一处口径，免得各自实现慢慢走偏。

    `_CODE_SQL` 仍然过滤 `cf.path`（原始路径）而不是归并后的路径：一个文件如果
    历史上曾位于 tests/ 或 docs/ 下，那部分 churn 不该被算进它后来作为生产源码
    的身份里。
    """
    if fold_renames:
        store.prepare_path_alias(project)
        return CANON_PATH_SQL, ALIAS_JOIN_SQL
    return "cf.path", ""


def _pct(values: list[float], q: float) -> float | None:
    """最近秩法分位数。样本为空返回 None 而不是 0 —— 0 会被误读成"间隔为 0 天"。"""
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


@dataclass(frozen=True)
class BugfixStats:
    total: int
    merges: int
    non_merge: int
    bugfix: int
    strict: int
    weak_only: int

    @property
    def ratio(self) -> float:
        return self.bugfix / self.non_merge if self.non_merge else 0.0

    @property
    def strict_ratio(self) -> float:
        return self.strict / self.non_merge if self.non_merge else 0.0

    def as_row(self, project: str) -> str:
        return (
            f"| {project} | {self.non_merge} | {self.bugfix} | {self.ratio:.1%} "
            f"| {self.strict} | {self.strict_ratio:.1%} | {self.weak_only} |"
        )

    def as_dict(self) -> dict[str, Any]:
        """`ratio` / `strict_ratio` 是 property，通用的 dataclass 序列化取不到，
        而这两个百分比正是第 6 章的结论数字 —— 必须显式导出。"""
        return {
            "total": self.total, "merges": self.merges, "non_merge": self.non_merge,
            "bugfix": self.bugfix, "ratio": self.ratio,
            "strict": self.strict, "strict_ratio": self.strict_ratio,
            "weak_only": self.weak_only,
        }


def bugfix_stats(store, project: str) -> BugfixStats:
    row = store.conn.execute(
        """
        SELECT COUNT(*) AS total,
               COALESCE(SUM(is_merge), 0) AS merges,
               COALESCE(SUM(CASE WHEN is_merge = 0 THEN 1 ELSE 0 END), 0) AS non_merge,
               COALESCE(SUM(CASE WHEN is_merge = 0 AND is_bugfix = 1 THEN 1 ELSE 0 END), 0) AS bugfix,
               COALESCE(SUM(CASE WHEN is_merge = 0 AND bugfix_strong = 1 THEN 1 ELSE 0 END), 0) AS strict
        FROM commit_fact WHERE project = ?
        """,
        (project,),
    ).fetchone()
    return BugfixStats(
        total=row["total"], merges=row["merges"], non_merge=row["non_merge"],
        bugfix=row["bugfix"], strict=row["strict"], weak_only=row["bugfix"] - row["strict"],
    )


def hotspot_table(store, project: str, top_n: int = 20, *, code_only: bool = True,
                  fold_renames: bool = True) -> list[dict[str, Any]]:
    """变更热点 + 缺陷修复密度。M2 的候选函数加权就用这张表。

    `code_only=True` 只看生产 .py 源码；关掉后会把 CHANGES / docs 一起算进来，
    用于"文档维护投入"这类另一类问题。

    `fold_renames=True`（默认）把重命名前后的路径归并到当前路径，否则被移动过的
    文件会被拆成多行、churn 各自偏小，榜单里还会混入工作树中已不存在的死路径。
    """
    key, join = _churn_path(store, project, fold_renames)
    rows = store.conn.execute(
        f"""
        SELECT {key} AS path,
               SUM(cf.added + cf.deleted) AS churn,
               COUNT(DISTINCT cf.sha) AS commits,
               COUNT(DISTINCT CASE WHEN c.is_bugfix = 1 THEN cf.sha END) AS bugfix_commits,
               COUNT(DISTINCT c.author) AS authors
        FROM commit_file cf
        JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
        {join}
        WHERE cf.project = ? AND c.is_merge = 0 {"AND " + _CODE_SQL if code_only else ""}
        GROUP BY {key}
        ORDER BY churn DESC, path ASC
        LIMIT ?
        """,
        (project, top_n),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["bugfix_share"] = d["bugfix_commits"] / d["commits"] if d["commits"] else 0.0
        out.append(d)
    return out


def recurring_files(store, project: str, min_months: int = 3, min_bugs: int = 4,
                    *, code_only: bool = True, fold_renames: bool = True) -> list[dict[str, Any]]:
    """反复出问题的文件：缺陷修复分布在 ≥min_months 个不同月份。

    这是"演化现象"里最有说服力的一类证据 —— 不是偶发，而是长期回归。

    这里归并重命名尤其要紧：一个文件的缺陷修复史被改名切成两段后，`months` 与
    `bugfix_commits` 都会各自变小，真正长期回归的文件可能整个掉出 HAVING 门槛。
    """
    key, join = _churn_path(store, project, fold_renames)
    rows = store.conn.execute(
        f"""
        SELECT {key} AS path,
               COUNT(DISTINCT cf.sha) AS bugfix_commits,
               COUNT(DISTINCT {_month('c.ts')}) AS months,
               MIN(date(c.ts, 'unixepoch')) AS first_bug,
               MAX(date(c.ts, 'unixepoch')) AS last_bug,
               COUNT(DISTINCT c.author) AS fixers
        FROM commit_file cf
        JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
        {join}
        WHERE cf.project = ? AND c.is_bugfix = 1 AND c.is_merge = 0
          AND {_CODE_SQL if code_only else "1 = 1"}
        GROUP BY {key}
        HAVING months >= ? AND bugfix_commits >= ?
        ORDER BY bugfix_commits DESC, months DESC, path ASC
        LIMIT 30
        """,
        (project, min_months, min_bugs),
    ).fetchall()
    return [dict(r) for r in rows]


def code_age(store, project: str, top_n: int = 20, *, code_only: bool = True,
             fold_renames: bool = True) -> list[dict[str, Any]]:
    """代码年龄：热点文件的首次/末次改动与跨度。

    "高 churn + 高年龄"是腐化的典型信号；"高 churn + 低年龄"通常是新代码不稳定。

    这个指标对重命名最敏感：不归并的话 `first_ts` 会退化成"最近一次改名的时间"
    而不是文件真实诞生时间 —— jinja 的 `src/jinja2/compiler.py` 会被算成 2020 年
    src 布局迁移时才出现的新代码，而它实际是项目最早的一批文件。年龄一错，
    "腐化 vs 新代码不稳定"的判读就整个反了。
    """
    key, join = _churn_path(store, project, fold_renames)
    rows = store.conn.execute(
        f"""
        SELECT {key} AS path,
               MIN(c.ts) AS first_ts, MAX(c.ts) AS last_ts,
               COUNT(DISTINCT cf.sha) AS commits,
               SUM(cf.added + cf.deleted) AS churn
        FROM commit_file cf
        JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
        {join}
        WHERE cf.project = ? AND c.is_merge = 0 {"AND " + _CODE_SQL if code_only else ""}
        GROUP BY {key}
        HAVING churn >= 200
        ORDER BY churn DESC, path ASC
        LIMIT ?
        """,
        (project, top_n),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["age_days"] = round((d["last_ts"] - d["first_ts"]) / 86400.0, 1)
        out.append(d)
    return out


def author_module_coupling(store, project: str, top_n: int = 12) -> list[dict[str, Any]]:
    """作者-模块耦合与巴士因子（bus factor）。

    `top_author_share` 接近 1 表示该目录只有一个人真正在改 —— 单点风险。
    """
    rows = store.conn.execute(
        f"""
        SELECT {_TOPDIR} AS module,
               COUNT(DISTINCT c.author) AS authors,
               COUNT(DISTINCT cf.sha) AS commits,
               COUNT(DISTINCT c.author || '|' || cf.path) AS author_paths
        FROM commit_file cf
        JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
        WHERE cf.project = ? AND c.is_merge = 0
        GROUP BY module
        ORDER BY commits DESC
        LIMIT ?
        """,
        (project, top_n),
    ).fetchall()

    out = []
    for r in rows:
        module = r["module"]
        top = store.conn.execute(
            f"""
            SELECT c.author AS author, COUNT(DISTINCT cf.sha) AS commits
            FROM commit_file cf
            JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
            WHERE cf.project = ? AND c.is_merge = 0 AND {_TOPDIR} = ?
            GROUP BY c.author ORDER BY commits DESC LIMIT 1
            """,
            (project, module),
        ).fetchone()
        d = dict(r)
        d["top_author"] = (top["author"] if top else "")
        d["top_author_share"] = (top["commits"] / d["commits"]) if (top and d["commits"]) else 0.0
        out.append(d)
    return out


def monthly_series(store, project: str) -> list[dict[str, Any]]:
    """月度时间序列：提交量、缺陷修复量、issue 开闭量。报告折线图的数据源。

    开与闭必须各自单独聚合：一条 1 月开、3 月关的 issue 要同时进 1 月的 opened
    和 3 月的 closed。若按 (opened_month, closed_month) 分组再用 opened_month 做键，
    同月开、不同月关的行会互相覆盖，月度 issue 数会静默偏小。
    """
    commits = {
        r["month"]: dict(r) for r in store.conn.execute(
            f"""
            SELECT {_month('ts')} AS month, COUNT(*) AS commits,
                   COALESCE(SUM(is_bugfix), 0) AS bugfix
            FROM commit_fact WHERE project = ? AND is_merge = 0
            GROUP BY month
            """,
            (project,),
        ).fetchall()
    }
    opened = {
        r["month"]: dict(r) for r in store.conn.execute(
            f"""
            SELECT {_month('opened_at')} AS month, COUNT(*) AS n,
                   COALESCE(SUM(is_bug), 0) AS bug_n
            FROM issue WHERE project = ?
            GROUP BY month
            """,
            (project,),
        ).fetchall()
    }
    closed = {
        r["month"]: int(r["n"]) for r in store.conn.execute(
            f"""
            SELECT {_month('closed_at')} AS month, COUNT(*) AS n
            FROM issue WHERE project = ? AND closed_at IS NOT NULL
            GROUP BY month
            """,
            (project,),
        ).fetchall()
    }
    months = sorted(m for m in (set(commits) | set(opened) | set(closed)) if m)
    out = []
    for m in months:
        c = commits.get(m, {})
        o = opened.get(m, {})
        out.append({
            "month": m,
            "commits": c.get("commits", 0),
            "bugfix_commits": c.get("bugfix", 0),
            "issues_opened": o.get("n", 0),
            "bug_issues_opened": o.get("bug_n", 0),
            "issues_closed": closed.get(m, 0),
        })
    return out


def issue_stats(store, project: str) -> dict[str, Any]:
    rows = store.conn.execute(
        "SELECT state, is_bug, opened_at, closed_at FROM issue WHERE project = ?", (project,)
    ).fetchall()
    lifetimes = [
        (r["closed_at"] - r["opened_at"]) / 86400.0
        for r in rows if r["closed_at"] and r["closed_at"] >= r["opened_at"]
    ]
    bug_lifetimes = [
        (r["closed_at"] - r["opened_at"]) / 86400.0
        for r in rows if r["is_bug"] and r["closed_at"] and r["closed_at"] >= r["opened_at"]
    ]
    total = len(rows)
    bug = sum(1 for r in rows if r["is_bug"])
    return {
        "total": total,
        "bug_reports": bug,
        "bug_share": bug / total if total else 0.0,
        "closed": sum(1 for r in rows if r["state"] == "closed"),
        "lifetime_p50": _pct(lifetimes, 0.5),
        "lifetime_p90": _pct(lifetimes, 0.9),
        "bug_lifetime_p50": _pct(bug_lifetimes, 0.5),
        "bug_lifetime_p90": _pct(bug_lifetimes, 0.9),
        "never_closed": sum(1 for r in rows if not r["closed_at"]),
    }


def hotspot_vs_bugfix_correlation(store, project: str, top_n: int = 50, *,
                                  code_only: bool = True,
                                  fold_renames: bool = True) -> dict[str, Any]:
    """研究问题：高 churn 文件的缺陷修复密度是否显著高于低 churn 文件。

    按 churn 把文件分成高/低两半，比较各自的 bug-fix commit 占比。这是个诚实的
    描述性对比，不是因果结论 —— 报告里必须这么写。

    churn 是这个对比的**自变量**，所以重命名归并在这里不是锦上添花：不归并的话
    一个高频改动文件会被拆成几条中等 churn 的记录，可能整体掉进"低 churn"组，
    两组差异被人为压平，结论方向都可能反。`fold_renames=False` 保留旧口径，
    便于在报告里把两种算法的结果并列，说明这个修正带来的影响有多大。
    """
    key, join = _churn_path(store, project, fold_renames)
    rows = store.conn.execute(
        f"""
        SELECT {key} AS path,
               SUM(cf.added + cf.deleted) AS churn,
               COUNT(DISTINCT cf.sha) AS commits,
               COUNT(DISTINCT CASE WHEN c.is_bugfix = 1 THEN cf.sha END) AS bugfix
        FROM commit_file cf
        JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
        {join}
        WHERE cf.project = ? AND c.is_merge = 0 {"AND " + _CODE_SQL if code_only else ""}
        GROUP BY {key}
        HAVING commits >= 3
        ORDER BY churn DESC, path ASC
        LIMIT ?
        """,
        (project, top_n * 2),
    ).fetchall()
    if len(rows) < 4:
        return {"available": False, "reason": "样本文件不足"}
    half = len(rows) // 2
    hi, lo = rows[:half], rows[half:]

    def share(group):
        commits = sum(g["commits"] for g in group)
        bugfix = sum(g["bugfix"] for g in group)
        return bugfix / commits if commits else 0.0, len(group)

    hi_share, hi_n = share(hi)
    lo_share, lo_n = share(lo)
    return {
        "available": True,
        "high_churn_files": hi_n,
        "low_churn_files": lo_n,
        "high_bugfix_share": hi_share,
        "low_bugfix_share": lo_share,
        "ratio": hi_share / lo_share if lo_share else None,
    }


def collect(store, project: str) -> dict[str, Any]:
    """一次把所有指标算出来，供 CLI 输出 JSON 与 Markdown。"""
    return {
        "project": project,
        "bugfix": bugfix_stats(store, project).as_dict(),
        "issues": issue_stats(store, project),
        "hotspots": hotspot_table(store, project),
        "recurring": recurring_files(store, project),
        "ages": code_age(store, project),
        "coupling": author_module_coupling(store, project),
        "monthly": monthly_series(store, project),
        "churn_vs_bugfix": hotspot_vs_bugfix_correlation(store, project),
    }
