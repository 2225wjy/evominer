"""重命名边采集：把 churn 统计的路径身份修正到"当前路径"（M1）。

为什么需要这一层
----------------
`gitlog.scan_history` 用 `--no-renames` 采集 numstat（取舍说明见该模块 docstring），
代价是同一逻辑文件在历史上的多个路径被当成互不相关的键。实测 pallets/jinja 的
`compiler.py`：

    jinja2/compiler.py                 248 commits  churn  8181   ← 当前已不存在
    src/jinja2/compiler.py              48 commits  churn  8062   ← 当前路径
    src/jinja/compiler.py                6 commits  churn  3696   ← 拼写修正期
    jinja2-compat/src/jinja2/compiler.py  2 commits  churn     6
    ------------------------------------------------------------------
    逻辑合计                                        churn 19945

于是两处失真：

1. M2 `ranking.rank()` 按**当前路径**查 `EvidenceStore.hotspots()`，只拿到 8062，
   即真实值的 40%。任何被移动过的文件，churn 权重都被系统性低估。
2. 热点榜本身混入死路径：jinja 前 20 热点里 10 条在当前工作树已不存在，榜首
   `jinja2/compiler.py` 就是其一。`metrics.hotspot_vs_bugfix_correlation()` 是
   报告第 6 章的核心结论，正建立在这个被切碎又混入死路径的 churn 上。

做法
----
补一次 `-M --diff-filter=R --name-status` 的重命名检测，把边写回
`commit_file.renamed_from`（该列 schema v2 就存在，此前恒为 NULL），再由
`EvidenceStore.path_aliases()` 归并成 `历史路径 -> 当前路径` 的映射。

选择**事后 UPDATE** 而不是改 `scan_history` 让它直接产出 4 元组：后者要重跑
全量历史扫描（jinja+flask+requests 共 15012 条提交），前者能把已入库的数据
就地修正，且 `renames` 子命令可以独立重跑。

成环问题
--------
重命名边可能成环 —— jinja 同时存在 `src/jinja/compiler.py -> src/jinja2/compiler.py`
和它的反向边（项目来回改过名）。所以归并用并查集而不是传递闭包，天然免疫环；
代表元取"组内最近一次提交时间最新"的路径，这样不读工作树也能确定当前身份，
整个文件被删除时退化为它最后使用的路径，同样是诚实的答案。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# _run_git 是 gitlog 的内部实现，同属 M1 且需要复用它的 core.quotePath=false
# 与统一报错口径，因此直接引用而不是再抄一份。
from .gitlog import GitError, _run_git, repo_is_valid

__all__ = ["RenameEdge", "scan_renames"]

# `--pretty=format:@%H` 产出的提交标记行。锚定整行且只允许十六进制，
# 避免把恰好叫 "@deadbeef" 的路径误判成提交边界。
_COMMIT_LINE = re.compile(r"^@([0-9a-f]{7,64})$")

DEFAULT_MIN_SCORE = 50


@dataclass(frozen=True)
class RenameEdge:
    """一次重命名：在 `sha` 这次提交里 `old` 变成了 `new`。

    `score` 是 git 的相似度百分比（`R100` = 内容完全一致）。它只作诊断用：
    低相似度的"重命名"实质是大改写，但路径身份确实变了，churn 归并照样收。
    """

    sha: str
    old: str
    new: str
    score: int


def scan_renames(
    repo_dir: Path | str,
    *,
    max_commits: int | None = None,
    since: str | None = None,
    author: str | None = None,
    min_score: int = DEFAULT_MIN_SCORE,
) -> list[RenameEdge]:
    """采集仓库历史里的全部重命名边（旧路径 → 新路径），按 git log 顺序返回。

    过滤参数必须与 `scan_history` 保持一致，否则边会指向未被采集的提交，
    `EvidenceStore.set_renamed_from` 更新不到任何行——调用方应当核对返回的
    更新数与边数是否一致。
    """
    repo_dir = Path(repo_dir)
    if not repo_is_valid(repo_dir):
        raise GitError(f"{repo_dir} 不是有效的 git 仓库")
    if not 0 <= min_score <= 100:
        raise ValueError(f"min_score 必须在 0..100，收到 {min_score}")

    args = ["--no-color", "--date-order"]
    if max_commits:
        args.append(f"--max-count={max_commits}")
    if since:
        args.append(f"--since={since}")
    if author:
        args.append(f"--author={author}")
    # -M<score>% 打开重命名检测；--diff-filter=R 只留重命名条目；--name-status
    # 给出 "R<相似度>\t旧\t新" 三列。合并提交不输出 diff，与 numstat 行为一致。
    args += [f"-M{min_score}%", "--diff-filter=R", "--name-status", "--pretty=format:@%H"]

    return _parse_name_status(_run_git(repo_dir, ["log"] + args))


def _parse_name_status(raw: str) -> list[RenameEdge]:
    """解析 `git log --name-status --diff-filter=R` 输出。

    只认恰好三列、首列形如 `R100` 的行。路径里含制表符会让列数变多，这种情况
    直接跳过——宁可漏一条边，也不要把新旧路径切错，切错会污染整个别名组。
    """
    edges: list[RenameEdge] = []
    sha: str | None = None
    for line in raw.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        marker = _COMMIT_LINE.match(line)
        if marker:
            sha = marker.group(1)
            continue
        if sha is None:
            continue
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        status, old, new = parts
        if not status.startswith("R") or not status[1:].isdigit():
            continue
        if not old or not new or old == new:
            continue
        edges.append(RenameEdge(sha=sha, old=old, new=new, score=int(status[1:])))
    return edges
