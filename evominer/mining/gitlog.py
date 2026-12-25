"""git 历史扫描：把 commit 变成 `CommitFact` 写入存证库。

## 为什么不用 GitPython 逐 commit 取 diff

`repo.iter_commits()` 每条提交都要起一个 git 子进程拿 numstat，flask 3832 条非合并提交
= 3832 次进程创建，实测分钟级；而**一次 `git log --numstat` 调用**读完全部历史是毫秒级。
所以这里用一次 subprocess 读批量数据，GitPython 只负责 clone 与仓库元信息。

## 解析方案

多行 commit message 是最容易把分隔符解析搞崩的地方：正文里可能出现制表符、空行，
甚至形如 `1\\t2\\tpath` 的行。因此拆成两次调用，各自用最不易冲突的控制字符：

1. 元信息 + numstat：`--pretty=format:"\\x1e%H\\x1f..."`。因为不含 `%B`，
   记录头保证单行，`\\x1e` 之后的行都是 numstat。
2. message 单独取：`--pretty=format:"%H\\x1f%B\\x1e"`。`\\x1e` 不可能出现在正常
   commit message 里，用它切记录最稳。

另外三个必须显式处理的 git 行为：

- `-c core.quotePath=false`：否则非 ASCII 路径（如 `数据/示例.txt`）被八进制转义引号包裹，
  路径统计直接错乱。
- `--no-renames`：重拆成"删除 + 新增"两行。churn 语义下这正是我们想要的（文件确实被
  改写），且避免解析 `{a => b}` 这种花括号路径格式。原重命名信息在 `commit_file.renamed_from`
  留空，报告里要写明这是有意取舍。
- 合并提交：`git log --numstat` 对 merge 不输出 diff。这类提交 `files` 为空、
  added/deleted 记 0，只保留 `is_merge=True` 供指标排除使用（见 `EvidenceStore.hotspots`）。
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..types import CommitFact
from .bugfix import judge

_GS = "\x1f"   # unit separator，字段之间
_RS = "\x1e"   # record separator，提交之间

_META_FORMAT = f"{_RS}%H{_GS}%an{_GS}%ae{_GS}%aI{_GS}%P"
_MESSAGE_FORMAT = f"%H{_GS}%B{_RS}"


class GitError(RuntimeError):
    """git 调用失败。带上 stderr，否则 CI 里只剩一句 exit code 1 无法排查。"""


def _run_git(repo_dir: Path, args: list[str]) -> str:
    cmd = ["git", "-c", "core.quotePath=false", "-C", str(repo_dir)] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise GitError(f"{' '.join(args[:2])} 失败 (exit {proc.returncode}): {proc.stderr.strip()[:400]}")
    return proc.stdout or ""


def repo_is_valid(repo_dir: Path | str) -> bool:
    p = Path(repo_dir)
    if not (p / ".git").exists():
        return False
    proc = subprocess.run(
        ["git", "-C", str(p), "rev-parse", "--git-dir"],
        capture_output=True, text=True,
    )
    return proc.returncode == 0


@dataclass(frozen=True)
class WorkingTreeStatus:
    """工作树与 HEAD 的一致性快照。

    `missing` 是 HEAD 里有、但在 index 或工作树中被删掉的条目数，
    `sample` 取前几个路径供报错信息使用。
    """

    intact: bool
    head_files: int
    missing: int
    sample: tuple[str, ...] = ()


def working_tree_status(repo_dir: Path | str) -> WorkingTreeStatus:
    """检查工作树是否完整（issue #34）。

    `repo_is_valid` 只回答"这是不是一个 git 仓库"，不回答"文件还在不在"。实测
    `data/repos/flask` 与 `requests` 的 index 和工作树被整个清空后它照样返回
    True（HEAD 与对象库完好，5566/6497 条提交都能正常读出），于是
    `clone_if_absent` 静默复用，M1 扫历史毫无异常，直到 M2 `rank()` 读源码文件
    时**静默返回 0 个候选函数**才暴露。

    用 `git status --porcelain` 而不是比对 `ls-files` 与 `ls-tree` 的条目数：
    后者会漏判"只删工作树、index 完好"这一形态（实测此时 `ls-files` 仍返回全量）。
    porcelain 的 XY 两列里 X=D 表示 index 删除、Y=D 表示工作树删除，两种都覆盖。
    """
    p = Path(repo_dir)
    try:
        head = _run_git(p, ["ls-tree", "-r", "--name-only", "HEAD"])
    except GitError:
        head = ""          # 尚无任何提交的空仓库，ls-tree HEAD 会失败
    head_files = sum(1 for line in head.split("\n") if line.strip())

    missing: list[str] = []
    for line in _run_git(p, ["status", "--porcelain"]).split("\n"):
        if len(line) > 3 and (line[0] == "D" or line[1] == "D"):
            missing.append(line[3:].strip())
    return WorkingTreeStatus(intact=not missing, head_files=head_files,
                             missing=len(missing), sample=tuple(missing[:5]))


def repair_working_tree(repo_dir: Path | str) -> int:
    """用 HEAD 恢复 index 与工作树，返回恢复的条目数；本来就完整则返回 0。

    会**丢弃本地未提交的改动**，因此绝不自动调用——只用于 `data/repos/*` 这类
    可从上游重新克隆的分析副本。已在合成仓库上验证两种损坏形态都能恢复：
    index 与工作树双清空（`ls-files` 0 → 全量）、以及仅工作树被删。
    """
    p = Path(repo_dir)
    if not repo_is_valid(p):
        raise GitError(f"{p} 不是有效的 git 仓库，无法修复")
    before = working_tree_status(p)
    if before.intact:
        return 0
    _run_git(p, ["restore", "--source=HEAD", "--staged", "--worktree", "."])
    after = working_tree_status(p)
    if not after.intact:
        raise GitError(
            f"{p} 修复后仍缺 {after.missing} 个条目（例 {', '.join(after.sample)}）；"
            "对象库可能已损坏，删掉目录重新克隆"
        )
    return before.missing


def clone_if_absent(url: str, dest: Path | str, *, bare: bool = False,
                    repair: bool = False) -> Path:
    """按需克隆。已存在则直接复用 —— 全组重跑分析时不该重复下载几十 MB。

    复用前先检查工作树完整性（issue #34）：损坏时默认**抛错而不是静默返回**，
    否则下游读源码的模块会拿到空结果却看不到任何报错。`repair=True` 表示授权
    就地用 HEAD 恢复（会丢弃本地未提交改动）。`bare=True` 的仓库本来就没有
    工作树，跳过检查。
    """
    dest = Path(dest)
    if dest.exists() and repo_is_valid(dest):
        if not bare:
            st = working_tree_status(dest)
            if not st.intact:
                if not repair:
                    raise GitError(
                        f"{dest} 是有效 git 仓库（HEAD 含 {st.head_files} 个文件），"
                        f"但工作树缺 {st.missing} 个条目（例 {', '.join(st.sample)}）。"
                        "M1 扫 git 历史不受影响，但任何读源码文件的下游会静默拿到空结果。"
                        f"修复：repair_working_tree('{dest}')，或调用时传 repair=True。"
                    )
                repair_working_tree(dest)
        return dest
    if dest.exists() and any(dest.iterdir()):
        raise GitError(f"{dest} 已存在但不是 git 仓库，拒绝覆盖")
    from git import Repo  # 延迟导入：只有真要克隆时才需要 GitPython

    dest.parent.mkdir(parents=True, exist_ok=True)
    Repo.clone_from(url, str(dest), bare=bare)
    return dest


def head_sha(repo_dir: Path | str) -> str:
    return _run_git(Path(repo_dir), ["rev-parse", "HEAD"]).strip()


def count_commits(repo_dir: Path | str, *, no_merges: bool = False) -> int:
    args = ["rev-list", "--count", "HEAD"]
    if no_merges:
        args.insert(1, "--no-merges")
    return int(_run_git(Path(repo_dir), args).strip())


# 小时位数放宽到 1~4：requests 里真实的脏数据是 "+518:00"（三位小时），
# 只写两位会让整个偏移匹配不上，兜底分支根本不触发。
_OFFSET = re.compile(r"([+-])(\d{1,4}):?(\d{2})$")


def _parse_iso(ts: str, *, on_anomaly=None, sha: str = "") -> datetime:
    """解析 `%aI`（形如 2026-05-01T12:34:56+08:00）。一条脏时间戳不该中断整轮扫描。

    git 允许作者时区写出非法值：`psf/requests` 里真实存在
    `2011-09-08T02:38:50+518:00`（偏移必须在 ±23:59 内）。

    **偏移合法性必须自己判定，不能交给 `fromisoformat`**：Python 3.12 会把
    `+05:99` 静默归一化成 `+06:39`，而 3.11 直接抛错——同一份数据在两个版本上
    会算出不同时间，CI 矩阵里就是随机失败。这里统一为：偏移越界就丢弃偏移、
    保留墙上时间并按 UTC 记录，同时通过 `on_anomaly` 上报原值与 sha 以便统计；
    连日期部分都解析不了的仍然抛错，不静默伪造时间。
    """
    m = _OFFSET.search(ts)
    if m and (int(m.group(2)) > 23 or int(m.group(3)) > 59):
        if on_anomaly:
            on_anomaly("invalid-offset", f"{sha[:8]} {ts}")
        ts = ts[: m.start()]
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError as exc:
        raise ValueError(f"无法解析提交时间 {ts!r}（{sha[:8]}）") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


_NUMSTAT = re.compile(r"^(?P<added>-|\d+)\t(?P<deleted>-|\d+)\t(?P<path>.+)$")


def _numstat_line(line: str) -> tuple[str, int, int] | None:
    m = _NUMSTAT.match(line.rstrip("\n"))
    if not m:
        return None
    added = m.group("added")
    deleted = m.group("deleted")
    # 二进制文件 numstat 是 "-\t-\tpath"：变更行数未知，计 0 而不是崩在 int("-")
    return (
        m.group("path"),
        0 if added == "-" else int(added),
        0 if deleted == "-" else int(deleted),
    )


def _messages(repo_dir: Path, filter_args: list[str]) -> dict[str, str]:
    """单独取 message：不能带 `--numstat`，否则 diff 行会拼进正文破坏解析。"""
    raw = _run_git(repo_dir, ["log", f"--pretty=format:{_MESSAGE_FORMAT}"] + filter_args)
    out: dict[str, str] = {}
    for record in raw.split(_RS):
        record = record.lstrip("\n")
        if not record:
            continue
        sha, _, body = record.partition(_GS)
        out[sha.strip()] = body
    return out


def _commits_and_files(repo_dir: Path, git_log_args: list[str]) -> Iterator[tuple[list[str], list[str]]]:
    """产出 (元信息字段列表, numstat 行列表)。"""
    raw = _run_git(repo_dir, ["log", f"--pretty=format:{_META_FORMAT}"] + git_log_args)
    for record in raw.split(_RS):
        record = record.lstrip("\n")
        if not record:
            continue
        head, _, rest = record.partition("\n")
        fields = head.split(_GS)
        if len(fields) < 5:
            continue
        yield fields, [ln for ln in rest.split("\n") if ln.strip()]


def scan_history(
    repo_dir: Path | str,
    project: str,
    *,
    max_commits: int | None = None,
    since: str | None = None,
    author: str | None = None,
    on_anomaly=None,
) -> Iterator[CommitFact]:
    """遍历仓库历史，逐条产出 `CommitFact`。

    `author` 传给 git 的 `--author`（子串匹配），用于把数据集缩到可控规模。
    `on_anomaly(kind, detail)` 接收可恢复的数据异常（非法时区等），供调用方计数。
    """
    repo_dir = Path(repo_dir)
    if not repo_is_valid(repo_dir):
        raise GitError(f"{repo_dir} 不是有效的 git 仓库")

    filter_args: list[str] = ["--no-color", "--date-order"]
    if max_commits:
        filter_args.append(f"--max-count={max_commits}")
    if since:
        filter_args.append(f"--since={since}")
    if author:
        filter_args.append(f"--author={author}")

    messages = _messages(repo_dir, filter_args)

    log_args = filter_args + ["--numstat", "--no-renames"]
    for fields, numstat_lines in _commits_and_files(repo_dir, log_args):
        sha, name, email, ts_raw, parents_raw = fields[:5]
        parents = [p for p in parents_raw.split() if p]
        added = deleted = 0
        files: list[tuple[str, int, int]] = []
        for line in numstat_lines:
            parsed = _numstat_line(line)
            if parsed is None:
                continue
            path, a, d = parsed
            files.append((path, a, d))
            added += a
            deleted += d

        message = messages.get(sha) or ""
        judgement = judge(message)
        yield CommitFact(
            sha=sha,
            project=project,
            author=f"{name} <{email}>",
            ts=_parse_iso(ts_raw, on_anomaly=on_anomaly, sha=sha),
            message=message or f"(no message) {sha[:8]}",
            is_bugfix=judgement.is_bugfix,
            added=added,
            deleted=deleted,
            files=tuple(files),
            is_merge=len(parents) > 1,
            parent_count=len(parents),
            bugfix_strong=judgement.is_bugfix and judgement.strong_only,
            bugfix_rules=judgement.matched,
        )


@dataclass(frozen=True)
class ScanReport:
    """一次扫描的规模快照，直接进报告第 6 章。"""

    project: str
    head: str
    total: int
    merges: int
    bugfix: int
    binary_or_zero_diff: int
    files_touched: int

    def as_markdown_row(self) -> str:
        bug_rate = f"{self.bugfix / (self.total - self.merges):.1%}" if self.total > self.merges else "n/a"
        return (
            f"| {self.project} | `{self.head[:8]}` | {self.total} | {self.merges} "
            f"| {self.bugfix} | {bug_rate} | {self.files_touched} |"
        )
