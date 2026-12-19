"""`qwerty` 存证库：SQLite 之上的唯一写入入口。

数据库文件名即课程要求中"数据库名称设置为 qwerty"的落点。

设计要点：
- 时间统一以 UTC epoch 秒（INTEGER）存储，另存一份 ISO 文本便于人读。
  直接存带时区的 ISO 字符串会让 `MAX(ts)`、分桶统计在跨时区提交上排序错误。
- 所有写入都是 upsert，重跑同一个仓库不会产生重复行。
- schema 有版本号，`SCHEMA_VERSION` 与 `meta` 表不一致时直接报错而不是静默改表。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .types import CandidateFunction, CommitFact, IssueRecord, Qwerty

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commit_fact (
    sha           TEXT    NOT NULL,
    project       TEXT    NOT NULL,
    author        TEXT    NOT NULL,
    ts            INTEGER NOT NULL,
    ts_iso        TEXT    NOT NULL,
    message       TEXT    NOT NULL,
    is_bugfix     INTEGER NOT NULL,
    is_merge      INTEGER NOT NULL,
    parent_count  INTEGER NOT NULL,
    added         INTEGER NOT NULL,
    deleted       INTEGER NOT NULL,
    bugfix_strong INTEGER NOT NULL DEFAULT 0,
    bugfix_rules  TEXT,
    PRIMARY KEY (project, sha)
);

CREATE TABLE IF NOT EXISTS commit_file (
    sha          TEXT NOT NULL,
    project      TEXT NOT NULL,
    path         TEXT NOT NULL,
    added        INTEGER NOT NULL,
    deleted      INTEGER NOT NULL,
    renamed_from TEXT,
    PRIMARY KEY (project, sha, path)
);

CREATE TABLE IF NOT EXISTS issue (
    project    TEXT    NOT NULL,
    issue_no   INTEGER NOT NULL,
    title      TEXT    NOT NULL,
    state      TEXT    NOT NULL,
    is_bug     INTEGER NOT NULL,
    opened_at  INTEGER NOT NULL,
    closed_at  INTEGER,
    labels     TEXT    NOT NULL,
    body       TEXT    NOT NULL,
    closing_pr INTEGER,
    body_langs TEXT,
    PRIMARY KEY (project, issue_no)
);

CREATE TABLE IF NOT EXISTS candidate_function (
    project     TEXT NOT NULL,
    path        TEXT NOT NULL,
    func_name   TEXT NOT NULL,
    lineno      INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    score       REAL NOT NULL,
    PRIMARY KEY (project, path, func_name, lineno)
);

CREATE TABLE IF NOT EXISTS qwerty_finding (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         TEXT NOT NULL,
    project        TEXT NOT NULL,
    func_name      TEXT NOT NULL,
    contract_src   TEXT NOT NULL,
    counterexample TEXT NOT NULL,
    verdict        TEXT NOT NULL,
    confidence     TEXT NOT NULL,
    upstream_issue TEXT,
    created_at     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS analysis_run (
    run_id        TEXT PRIMARY KEY,
    started_at    INTEGER NOT NULL,
    finished_at   INTEGER,
    tool_versions TEXT,
    coverage_pct  REAL,
    notes         TEXT
);

CREATE INDEX IF NOT EXISTS ix_commit_project_ts ON commit_fact (project, ts);
CREATE INDEX IF NOT EXISTS ix_commit_bugfix ON commit_fact (project, is_bugfix);
CREATE INDEX IF NOT EXISTS ix_cf_path ON commit_file (project, path);
CREATE INDEX IF NOT EXISTS ix_issue_bug ON issue (project, is_bug);
CREATE INDEX IF NOT EXISTS ix_finding_project ON qwerty_finding (project, verdict);
"""

# churn 类查询共用的路径归并片段。`temp.path_alias` 由 `prepare_path_alias()` 装载，
# 只存在于当前连接、不落盘，所以 SCHEMA_VERSION 不用动（版本不匹配会直接抛错，
# 加表就得连带迁移已入库的 15012 条提交，代价完全不划算）。
# metrics 里三处 churn 查询复用这两个常量，避免四处各写一遍归并口径然后慢慢走偏。
CANON_PATH_SQL = "COALESCE(pa.canonical, cf.path)"
ALIAS_JOIN_SQL = (
    "LEFT JOIN temp.path_alias pa ON pa.project = cf.project AND pa.path = cf.path"
)


def _epoch(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt.tzinfo \
        else dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class QwertyStore:
    """四个模块共用的存证库连接。"""

    def __init__(self, path: str | os.PathLike[str] = "data/qwerty.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._ensure_schema()

    # ---------- 生命周期 ----------

    def _ensure_schema(self) -> None:
        with self.conn:
            self.conn.executescript(_SCHEMA)
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                self.conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row["value"]) != SCHEMA_VERSION:
                raise sqlite3.DatabaseError(
                    f"{self.path} 的 schema 版本为 {row['value']}，代码期望 {SCHEMA_VERSION}；"
                    "删库重跑或走迁移，不要静默改表"
                )

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "QwertyStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------- M1 写入 ----------

    def commit_facts(self, rows: list[CommitFact]) -> int:
        """写入提交与逐文件变更，返回提交数。"""
        if not rows:
            return 0
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO commit_fact (sha, project, author, ts, ts_iso, message,
                                    is_bugfix, is_merge, parent_count, added, deleted,
                                    bugfix_strong, bugfix_rules)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project, sha) DO UPDATE SET
                    author = excluded.author,
                    ts = excluded.ts,
                    ts_iso = excluded.ts_iso,
                    message = excluded.message,
                    is_bugfix = excluded.is_bugfix,
                    is_merge = excluded.is_merge,
                    parent_count = excluded.parent_count,
                    added = excluded.added,
                    deleted = excluded.deleted,
                    bugfix_strong = excluded.bugfix_strong,
                    bugfix_rules = excluded.bugfix_rules
                """,
                [
                    (
                        r.sha, r.project, r.author, _epoch(r.ts), _iso(r.ts), r.message,
                        int(r.is_bugfix), int(r.is_merge), r.parent_count, r.added, r.deleted,
                        int(r.bugfix_strong), ",".join(r.bugfix_rules) or None,
                    )
                    for r in rows
                ],
            )
            file_rows = [
                (f.sha, f.project, path, added, deleted, renamed)
                for f in rows
                for path, added, deleted, renamed in _expand_files(f.files)
            ]
            if file_rows:
                self.conn.executemany(
                    """
                    INSERT INTO commit_file (sha, project, path, added, deleted, renamed_from)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (project, sha, path) DO UPDATE SET
                        added = excluded.added,
                        deleted = excluded.deleted,
                        renamed_from = excluded.renamed_from
                    """,
                    file_rows,
                )
        return len(rows)

    def set_renamed_from(self, project: str, edges) -> int:
        """把重命名边写回 `commit_file.renamed_from`，返回真正更新到的行数。

        `--no-renames` 采集下，一次重命名在 numstat 里是"删旧 + 增新"两行；这里给
        **新路径那一行**标注它来自哪个旧路径，与列名语义一致。旧路径的行保持 NULL
        ——它的历史 churn 由 `path_aliases()` 反向归并到当前路径。

        走事后 UPDATE 而不是让 `scan_history` 直接产出四元组：后者要重跑全量历史
        扫描（三个项目共 15012 条提交），前者能把已入库的数据就地修正，而且
        `renames` 子命令可以独立重跑。

        返回值小于边数说明有边指向未被采集的提交（`scan_renames` 的过滤参数与
        `scan_history` 不一致），调用方应当把这个差值打出来，否则会静默丢边。
        """
        edges = list(edges)
        if not edges:
            return 0
        before = self.conn.total_changes
        with self.conn:
            self.conn.executemany(
                "UPDATE commit_file SET renamed_from = ? "
                "WHERE project = ? AND sha = ? AND path = ?",
                [(e.old, project, e.sha, e.new) for e in edges],
            )
        return self.conn.total_changes - before

    def issue_records(self, rows: list[IssueRecord]) -> int:
        if not rows:
            return 0
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO issue (project, issue_no, title, state, is_bug, opened_at,
                                   closed_at, labels, body, closing_pr, body_langs)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project, issue_no) DO UPDATE SET
                    title = excluded.title,
                    state = excluded.state,
                    is_bug = excluded.is_bug,
                    opened_at = excluded.opened_at,
                    closed_at = excluded.closed_at,
                    labels = excluded.labels,
                    body = excluded.body,
                    closing_pr = COALESCE(excluded.closing_pr, issue.closing_pr),
                    body_langs = COALESCE(excluded.body_langs, issue.body_langs)
                """,
                [
                    (
                        r.project, r.issue_no, r.title, r.state, int(r.is_bug), _epoch(r.opened_at),
                        _epoch(r.closed_at) if r.closed_at else None,
                        ",".join(r.labels), r.body,
                        r.closing_pr, ",".join(r.body_langs) if r.body_langs else None,
                    )
                    for r in rows
                ],
            )
        return len(rows)

    def set_issue_body_langs(self, project: str, issue_no: int, langs: tuple[str, ...]) -> None:
        """只更新渲染层特征，不动 API 已知字段。

        空元组也要写入（存空串而非 NULL），否则无法区分"没解析过"和"解析过但没有代码块"。
        """
        with self.conn:
            self.conn.execute(
                "UPDATE issue SET body_langs = ? WHERE project = ? AND issue_no = ?",
                (",".join(langs), project, issue_no),
            )

    def start_run(self, run_id: str, *, tool_versions: dict[str, str] | None = None,
                  notes: str = "") -> None:
        """记录一次分析的来源。报告里的每个数字都应能回溯到某个 run_id。"""
        import json

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO analysis_run (run_id, started_at, tool_versions, notes)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (run_id) DO UPDATE SET
                    started_at = excluded.started_at,
                    tool_versions = excluded.tool_versions,
                    notes = excluded.notes
                """,
                (run_id, _epoch(datetime.now(timezone.utc)),
                 json.dumps(tool_versions or {}, ensure_ascii=False), notes),
            )

    def finish_run(self, run_id: str, *, coverage_pct: float | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE analysis_run SET finished_at = ?, coverage_pct = COALESCE(?, coverage_pct) "
                "WHERE run_id = ?",
                (_epoch(datetime.now(timezone.utc)), coverage_pct, run_id),
            )

    # ---------- M2/M3/M4 写入（M1 只负责建表） ----------

    def candidate_functions(self, rows: list[CandidateFunction]) -> int:
        if not rows:
            return 0
        import json

        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO candidate_function (project, path, func_name, lineno, metrics_json, score)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (project, path, func_name, lineno) DO UPDATE SET
                    metrics_json = excluded.metrics_json,
                    score = excluded.score
                """,
                [
                    (
                        r.project, r.path, r.func_name, r.lineno,
                        json.dumps({
                            "cyclomatic": r.cyclomatic, "max_depth": r.max_depth,
                            "has_type_hints": r.has_type_hints, "pattern_hits": list(r.pattern_hits),
                            "executed_at_runtime": r.executed_at_runtime,
                        }),
                        r.score,
                    )
                    for r in rows
                ],
            )
        return len(rows)

    def add_finding(self, f: Qwerty) -> int:
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO qwerty_finding (run_id, project, func_name, contract_src,
                                            counterexample, verdict, confidence,
                                            upstream_issue, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.run_id, f.project, f.func_name, f.contract_src, f.counterexample,
                    f.verdict, f.confidence, f.upstream_issue, _epoch(f.created_at),
                ),
            )
            return int(cur.lastrowid or 0)

    # ---------- 读取 ----------

    def path_aliases(self, project: str) -> dict[str, str]:
        """历史路径 → 当前路径 的归并映射，只含确实被改名过的路径。

        边取自 `commit_file.renamed_from`（`renamed_from → path`）。项目可能来回
        改名——jinja 同时有 `src/jinja/x → src/jinja2/x` 和它的反向边——所以用
        并查集而不是传递闭包，天然免疫环。

        代表元取组内 `MAX(commit_fact.ts)` 最大的路径，即"最近还被改过的那个名字"。
        这样不需要读工作树就能确定当前身份（`data/repos/*` 可能只有 .git 没有检出），
        文件整体被删除时退化为它最后使用的路径，同样是诚实的答案。
        """
        edges = self.conn.execute(
            "SELECT DISTINCT renamed_from AS old, path AS new FROM commit_file "
            "WHERE project = ? AND renamed_from IS NOT NULL AND renamed_from <> ''",
            (project,),
        ).fetchall()
        if not edges:
            return {}

        last_ts = {
            r["path"]: r["last_ts"]
            for r in self.conn.execute(
                "SELECT cf.path AS path, MAX(c.ts) AS last_ts FROM commit_file cf "
                "JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha "
                "WHERE cf.project = ? GROUP BY cf.path",
                (project,),
            )
        }

        parent: dict[str, str] = {}

        def find(node: str) -> str:
            parent.setdefault(node, node)
            root = node
            while parent[root] != root:
                root = parent[root]
            while parent[node] != root:          # 路径压缩
                parent[node], node = root, parent[node]
            return root

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            # 把"最近提交较旧"的根挂到"较新"的根下面，代表元即当前路径。
            # 同 ts 时用路径字典序兜底，保证结果与边的读入顺序无关（可复现）。
            if (last_ts.get(ra, -1), ra) >= (last_ts.get(rb, -1), rb):
                parent[rb] = ra
            else:
                parent[ra] = rb

        for e in edges:
            union(e["old"], e["new"])

        return {node: find(node) for node in list(parent) if node != find(node)}

    def prepare_path_alias(self, project: str) -> bool:
        """把 `path_aliases()` 装进 `temp.path_alias`，返回是否存在别名。

        用 SQLite 临时表而不是把行搬回 Python 聚合：四处 churn 查询都带
        `COUNT(DISTINCT sha)`、`HAVING`、`LIMIT`，在 SQL 里一次算完既省事也不会把
        分组口径写歪。临时表按 (project, path) 主键、只覆盖本项目的行，因此不会
        串到别的项目；它不落盘，所以冻结的 schema 一个字节都没动。
        """
        self.conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS path_alias ("
            "project TEXT NOT NULL, path TEXT NOT NULL, canonical TEXT NOT NULL, "
            "PRIMARY KEY (project, path))"
        )
        alias = self.path_aliases(project)
        with self.conn:
            self.conn.execute("DELETE FROM temp.path_alias WHERE project = ?", (project,))
            if alias:
                self.conn.executemany(
                    "INSERT INTO temp.path_alias (project, path, canonical) VALUES (?, ?, ?)",
                    [(project, old, new) for old, new in alias.items()],
                )
        return bool(alias)

    def hotspots(self, project: str, top_n: int = 50, *,
                 fold_renames: bool = True) -> list[tuple[str, int]]:
        """变更热点：返回 [(path, churn)]，M2 用它给候选函数加权。

        排除 merge 提交，否则一次大分支合并会把热点文件排名整个顶上去。

        `fold_renames=True`（默认）先把重命名前后的路径归并到当前路径再聚合，
        否则被移动过的文件 churn 会被切碎、热点榜还会混入工作树里已不存在的
        死路径（jinja 实测前 20 里占 10 条）。传 False 得到旧的按历史路径切碎
        的口径——两者差值可以直接写进报告，量化重命名对 churn 统计的影响。
        """
        if fold_renames:
            self.prepare_path_alias(project)
        key = CANON_PATH_SQL if fold_renames else "cf.path"
        join = ALIAS_JOIN_SQL if fold_renames else ""
        rows = self.conn.execute(
            f"""
            SELECT {key} AS path, SUM(cf.added + cf.deleted) AS churn
            FROM commit_file cf
            JOIN commit_fact c ON c.project = cf.project AND c.sha = cf.sha
            {join}
            WHERE cf.project = ? AND c.is_merge = 0
            GROUP BY {key}
            ORDER BY churn DESC, path ASC
            LIMIT ?
            """,
            (project, top_n),
        ).fetchall()
        return [(r["path"], int(r["churn"])) for r in rows]

    def counts(self, project: str) -> dict[str, int]:
        r = self.conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM commit_fact WHERE project = ?) AS commits,
                (SELECT COUNT(*) FROM commit_fact WHERE project = ? AND is_bugfix = 1) AS bugfix_commits,
                (SELECT COUNT(*) FROM commit_fact WHERE project = ? AND is_merge = 1) AS merge_commits,
                (SELECT COUNT(*) FROM commit_file WHERE project = ?) AS commit_files,
                (SELECT COUNT(DISTINCT path) FROM commit_file WHERE project = ?) AS touched_files,
                (SELECT COUNT(DISTINCT author) FROM commit_fact WHERE project = ?) AS authors,
                (SELECT COUNT(*) FROM issue WHERE project = ?) AS issues
            """,
            (project,) * 7,
        ).fetchone()
        return {k: int(r[k]) for k in r.keys()}

    def findings(self, run_id: str | None = None) -> list[Qwerty]:
        if run_id is None:
            rows = self.conn.execute("SELECT * FROM qwerty_finding").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM qwerty_finding WHERE run_id = ?", (run_id,)
            ).fetchall()
        return [
            Qwerty(
                run_id=r["run_id"], project=r["project"], func_name=r["func_name"],
                contract_src=r["contract_src"], counterexample=r["counterexample"],
                verdict=r["verdict"], confidence=r["confidence"],
                upstream_issue=r["upstream_issue"],
                created_at=datetime.fromtimestamp(r["created_at"], tz=timezone.utc),
            )
            for r in rows
        ]


def _expand_files(files):
    """把 (path, added, deleted) 或 (path, added, deleted, renamed_from) 归一化成 4 元组。"""
    for item in files:
        if len(item) == 3:
            path, added, deleted = item
            yield (path, added, deleted, None)
        else:
            yield item
