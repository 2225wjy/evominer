"""GitHub REST 采集：issue 事实与关闭 PR 溯源。

## 为什么必须先做配额设计再写业务代码

未认证请求限制是 **60 次/小时**。一次 `per_page=100` 的分页能取 100 条 issue，看似不多，
但 requests 有约 5000 条 issue 就是 50 次请求 —— 一次跑不完，第二次直接 403。真跑的时候
表现为"脚本卡住不动"或"抓到一半突然空列表"，很难定位。所以本模块把三件事前置：

1. **请求前检查** `X-RateLimit-Remaining`，低于阈值直接抛 `RateLimitError` 并告知何时恢复，
   而不是等 GitHub 返回 403 再猜原因。
2. **ETag 条件请求 + 本地缓存**：GitHub 对 `If-None-Match` 命中返回 304，**不计入配额**。
   重跑分析（本项目会反复重跑）几乎不消耗配额。
3. **`budget` 硬上限**：一个失控的循环不该把整小时配额烧光。

认证：读环境变量 `GITHUB_TOKEN`（细粒度 token 只需 public_repo 读权限）。有 token 时
配额 5000/小时，全量抓三个项目绰绰有余；CI 里用 secrets 注入。

## `is_bug` 判定口径（与 commit 侧的 is_bugfix 是两件事，报告里不能混）

- 有 label 且命中 bug 类标签 → True
- 无 bug 标签但标题命中缺陷词 → True
- 两者都不满足 → False

标签优先于标题：GitHub 项目普遍用 `bug` / `kind: bug` / `topic: bug` 等命名，
标签是维护者的人工判断，可信度高于我们自己正则扫标题。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha1
from pathlib import Path
from typing import Any, Iterator

import requests

API_ROOT = "https://api.github.com"
_ACCEPT = "application/vnd.github+json"
_API_VERSION = "2022-11-28"
_DEFAULT_UA = "qwerty-evolution-mining/0.1 (course project)"

_BUG_LABEL = re.compile(r"(?:^|[:/\-_ ])bug(?:$|s\b|[:/\-_ ])|defect|regression|crash|incorrect|fault", re.I)
_BUG_TITLE = re.compile(
    r"\b(?:bug|crash|errors?|exception|traceback|regression|defect|fails?|failure|broken"
    r"|incorrect|invalid|wrong|unexpected|unable to|cannot|does ?n[o']t work|hang|leak"
    r"|deadlock|race condition|undefined|misbehav\w*)\b",
    re.I,
)


class RateLimitError(RuntimeError):
    """配额不足。`reset_at` 供 CLI 打印"还剩多久"，而不是让人对着黑屏猜。"""

    def __init__(self, message: str, reset_at: datetime | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


def is_bug_issue(labels: tuple[str, ...], title: str) -> bool:
    """issue 是否算缺陷报告。标签优先，标签为空才看标题。"""
    if any(_BUG_LABEL.search(lb) for lb in labels):
        return True
    return bool(_BUG_TITLE.search(title or ""))


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass(frozen=True)
class Page:
    items: list[dict[str, Any]]
    next_url: str | None
    status: int
    from_cache: bool


def _next_link(link_header: str | None) -> str | None:
    """解析 RFC 5988 Link 头里的 rel="next"。用 header 而不是"页短于 per_page 即结束"，
    因为过滤/删除会让中间页变短，那种判据会静默漏数据。"""
    if not link_header:
        return None
    for part in link_header.split(","):
        m = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"', part)
        if m:
            return m.group(1)
    return None


class GitHubClient:
    """带 ETag 缓存与配额保护的极简 GitHub 客户端。

    `transport` 参数用于注入假的 requests session，让单元测试不碰网络。
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        cache_dir: str | os.PathLike[str] = "data/cache",
        session: requests.Session | None = None,
        min_remaining: int = 3,
        timeout: float = 20.0,
        budget: int | None = None,
    ) -> None:
        self.token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = session or requests.Session()
        self.min_remaining = min_remaining
        self.timeout = timeout
        self.budget = budget
        self.spent = 0
        self.from_cache = 0
        self.headers = {
            "Accept": _ACCEPT,
            "X-GitHub-Api-Version": _API_VERSION,
            "User-Agent": _DEFAULT_UA,
        }
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        self.rate = {"remaining": None, "limit": None, "reset": None}

    # ---------- 配额 ----------

    def _update_rate(self, resp: requests.Response) -> None:
        for key in ("limit", "remaining", "reset"):
            raw = resp.headers.get(f"X-RateLimit-{key.title()}")
            if raw is not None and raw.isdigit():
                self.rate[key] = int(raw)

    def _guard_quota(self) -> None:
        remaining = self.rate["remaining"]
        if self.budget is not None and self.spent >= self.budget:
            raise RateLimitError(f"已达到本次运行设定的请求上限 {self.budget}，配额保护中止")
        if remaining is not None and remaining < self.min_remaining:
            reset_at = self.reset_time()
            hint = f"，{int((reset_at - datetime.now(timezone.utc)).total_seconds())} 秒后恢复" if reset_at else ""
            raise RateLimitError(
                f"GitHub API 剩余配额 {remaining} < 阈值 {self.min_remaining}{hint}。"
                "请设置 GITHUB_TOKEN（配额从 60/小时 提升到 5000/小时）或缩小抓取范围",
                reset_at,
            )

    def reset_time(self) -> datetime | None:
        raw = self.rate.get("reset")
        return datetime.fromtimestamp(raw, tz=timezone.utc) if raw else None

    # ---------- 缓存 ----------

    def _cache_file(self, url: str) -> Path:
        return self.cache_dir / (sha1(url.encode("utf-8")).hexdigest() + ".json")

    def _load_cache(self, url: str) -> tuple[str | None, Any]:
        f = self._cache_file(url)
        if not f.exists():
            return None, None
        try:
            blob = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None, None  # 缓存损坏不影响正确性，退回真实请求
        return blob.get("etag"), blob.get("data")

    def _save_cache(self, url: str, etag: str | None, data: Any) -> None:
        if etag is None:
            return
        self._cache_file(url).write_text(
            json.dumps({"url": url, "etag": etag, "data": data}, ensure_ascii=False), encoding="utf-8"
        )

    # ---------- 请求 ----------

    def request(self, url: str, *, params: dict[str, Any] | None = None) -> Page:
        if not url.startswith("http"):
            url = f"{API_ROOT}{url}"
        if params:
            from urllib.parse import urlencode

            url = f"{url}?{urlencode(params)}" if "?" not in url else f"{url}&{urlencode(params)}"

        cached_etag, cached_data = self._load_cache(url)
        headers = dict(self.headers)
        if cached_etag:
            headers["If-None-Match"] = cached_etag

        self._guard_quota()
        resp = self._send_with_retry(url, headers)
        self._update_rate(resp)
        self.spent += 1

        if resp.status_code == 304:
            self.from_cache += 1
            return Page(cached_data if isinstance(cached_data, list) else [cached_data],
                        None, 304, True)

        if resp.status_code == 404:
            raise LookupError(f"{url} → 404，检查 owner/repo 拼写或可见性")
        if resp.status_code in (401, 403):
            body = resp.text[:200]
            raise RateLimitError(f"GitHub 拒绝请求 ({resp.status_code}): {body}", self.reset_time())
        resp.raise_for_status()

        data = resp.json()
        etag = resp.headers.get("ETag")
        payload = data if isinstance(data, list) else [data]
        self._save_cache(url, etag, data)
        items = payload if isinstance(data, list) else [data]
        return Page(items, _next_link(resp.headers.get("Link")), resp.status_code, False)

    def _send_with_retry(self, url: str, headers: dict[str, str], attempts: int = 3) -> requests.Response:
        """仅对 5xx / 连接错误退避重试；二次限流(reset 在 1 小时内)也走这里等一会儿。"""
        last: Exception | None = None
        for i in range(attempts):
            try:
                resp = self.session.get(url, headers=headers, timeout=self.timeout)
            except requests.ConnectionError as exc:
                last = exc
                time.sleep(min(2 ** i, 8))
                continue
            if resp.status_code < 500:
                if resp.status_code == 403 and resp.headers.get("Retry-After"):
                    time.sleep(min(float(resp.headers["Retry-After"]), 30.0))
                    continue
                return resp
            time.sleep(min(2 ** i, 8))
        raise RateLimitError(f"{url} 连续 {attempts} 次失败：{last}")

    def paginate(self, path: str, *, params: dict[str, Any] | None = None, max_items: int | None = None) -> Iterator[dict]:
        merged = dict(params or {})
        merged.setdefault("per_page", "100")
        url: str | None = f"{API_ROOT}{path}"
        first = True
        count = 0
        while url:
            if first:
                page = self.request(url, params=merged)
                first = False
            else:
                page = self.request(url)
            for item in page.items:
                yield item
                count += 1
                if max_items and count >= max_items:
                    return
            url = page.next_url

    # ---------- 业务 ----------

    def repo_meta(self, project: str) -> dict[str, Any]:
        return self.request(f"/repos/{project}").items[0]

    def issues(self, project: str, *, state: str = "all", labels: str | None = None,
               max_issues: int | None = None, sort: str = "created") -> Iterator[dict]:
        params: dict[str, Any] = {"state": state, "sort": sort, "direction": "asc"}
        if labels:
            params["labels"] = labels
        yield from self.paginate(f"/repos/{project}/issues", params=params, max_items=max_issues)

    def timeline(self, project: str, issue_no: int) -> list[dict]:
        """issue 的时间线，用于找"哪个 PR 关掉了它"。"""
        return list(self.paginate(f"/repos/{project}/issues/{issue_no}/timeline", max_items=100))


def closing_pr_from_events(events: list[dict]) -> int | None:
    """从时间线里推断关闭该 issue 的 PR 编号。

    优先信 `closed` 事件自带的 commit_id（说明是直接 commit 关的，无 PR）；
    否则找 `cross-referenced` 里来自已合并 PR 的引用。issue API 不提供这个字段，
    只能从时间线推 —— 这是"修复间隔"指标的关键数据来源。
    """
    for ev in reversed(events):
        if ev.get("event") == "closed" and ev.get("commit_id"):
            return None  # 由提交直接关闭，无 PR
    for ev in reversed(events):
        if ev.get("event") != "cross-referenced":
            continue
        src = (ev.get("source") or {}).get("issue") or {}
        if src.get("pull_request") and src.get("state") in ("closed", "merged"):
            return int(src["number"])
    return None


def build_issue_records(project: str, raws: list[dict]) -> list[Any]:
    from ..types import IssueRecord

    out = []
    for raw in raws:
        if raw.get("pull_request"):
            continue  # issue 列表接口把 PR 也算在内，不滤掉会让 issue 数虚高
        labels = tuple(lb["name"] if isinstance(lb, dict) else str(lb) for lb in raw.get("labels") or [])
        title = raw.get("title") or ""
        out.append(IssueRecord(
            project=project,
            issue_no=int(raw["number"]),
            title=title,
            state=raw.get("state") or "unknown",
            is_bug=is_bug_issue(labels, title),
            opened_at=_parse_dt(raw.get("created_at")) or datetime.now(timezone.utc),
            body=raw.get("body") or "",
            labels=labels,
            closed_at=_parse_dt(raw.get("closed_at")),
        ))
    return out
