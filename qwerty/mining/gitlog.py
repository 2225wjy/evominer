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
  added/deleted 记 0，只保留 `is_merge=True` 供指标排除使用（见 `QwertyStore.hotspots`）。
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


def clone_if_absent(url: str, dest: Path | str, *, bare: bool = False) -> Path:
    """按需克隆。已存在则直接复用 —— 全组重跑分析时不该重复下载几十 MB。"""
    dest = Path(dest)
    if dest.exists() and repo_is_valid(dest):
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
