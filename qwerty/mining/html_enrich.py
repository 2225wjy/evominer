"""用 beautifulsoup4 补齐 REST API 拿不到的字段。

## 为什么需要它（课程要求"用到 bs4"，但更要说明为什么非它不可）

`GET /repos/{owner}/{repo}/issues/{n}` 返回的 `body` 是**原始 Markdown 文本**。
而我们要统计的是"维护者实际看到了什么"：代码块语言、是否有可复现片段、是否贴了 traceback。
GitHub 前端会做的处理（语法高亮分语言、把 ``` 渲染成 `div.highlight-source-python`、
折叠长日志）只在渲染后的 HTML 里存在。所以：

- 纯 Markdown 文本 → API 足够，不需要 bs4
- **渲染后的呈现特征** → 必须解析 HTML，这是 bs4 在本项目的唯一正当用途

本项目**不用爬虫抓取项目内容做可视化**（课程明确禁止"爬数据画个图"类题目）。这里的 HTML
解析只是把已有的缺陷报告按其呈现形态结构化，输入仍然是 GitHub 的 issue 页面。

## 结构选择器为什么写得很宽松

GitHub 前端改版频繁（历史上从 `div.highlight` 迁移到 React 渲染容器），只依赖单一 class
会在某次改版后静默返回空列表，把"报告里有多少带复现代码"这个数字悄悄变成 0，而且没人报错。
因此这里叠加多种识别策略，并在**完全识别不出语言时返回空元组而不是猜测**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

# 已知的语言类名前缀（GitHub 语法高亮容器）
_SOURCE_CLASS = re.compile(r"highlight-source-([\w+-]+)", re.I)
_LANGUAGE_CLASS = re.compile(r"\blanguage-([\w+-]+)", re.I)
_DATA_LANG = re.compile(r"^(?:data-(?:gql-)?lang|data-language)$", re.I)

# 交互式 Python 会话：```py-repl 或正文以 >>> 开头
_TRACEBACK = re.compile(r"Traceback \(most recent call last\)")
_REPL_PROMPT = re.compile(r"^\s*>>> ", re.M)
_INSTALL_CMD = re.compile(r"\b(?:pip\s+install|python\s+-m\s+pip)\b", re.I)

# 这些语言说明"不是可运行的最小复现"
_NON_CODE_LANGS = frozenset({"text", "plaintext", "plain", "console", "shell", "bash", "sh", "log"})


@dataclass(frozen=True)
class ReportShape:
    """一条缺陷报告的呈现特征。

    报告第 6 章用它回答："缺陷报告质量与修复间隔有没有关系" —— 这是把 bs4
    从"凑库"变成"有分析价值"的关键。
    """

    langs: tuple[str, ...]
    code_block_count: int
    has_traceback: bool
    has_repl_session: bool
    has_runnable_repro: bool
    body_chars: int

    def as_row(self) -> str:
        return (
            f"{'/'.join(self.langs) or '—'} | {self.code_block_count} "
            f"| {'是' if self.has_traceback else '否'} | {'是' if self.has_runnable_repro else '否'}"
        )


def _langs_from_classes(node) -> list[str]:
    out: list[str] = []
    classes = node.get("class") or []
    for cls in classes:
        m = _SOURCE_CLASS.fullmatch(cls) or _SOURCE_CLASS.search(cls)
        if m:
            out.append(m.group(1).lower())
        m = _LANGUAGE_CLASS.search(cls)
        if m:
            out.append(m.group(1).lower())
    return out


def extract_code_block_langs(html: str) -> tuple[str, ...]:
    """抽取代码块语言标签，识别不出则返回空元组（绝不猜 python）。"""
    if not html:
        return ()
    soup = BeautifulSoup(html, "html.parser")
    found: list[str] = []

    for node in soup.find_all("div"):
        found.extend(_langs_from_classes(node))

    # 兜底：<pre><code class="language-python"> 与 <div data-lang="python">
    for node in soup.find_all(["pre", "code"]):
        found.extend(_langs_from_classes(node))

    for node in soup.find_all(True):
        for attr, val in (node.attrs or {}).items():
            if _DATA_LANG.match(attr) and isinstance(val, str) and val.strip():
                found.append(val.strip().lower())

    seen: dict[str, None] = {}
    for lang in found:
        seen.setdefault(lang, None)
    return tuple(seen)


def report_shape(html: str, raw_markdown: str = "") -> ReportShape:
    """从渲染后的 issue HTML + 原始 Markdown 推导报告形态特征。"""
    langs = extract_code_block_langs(html)
    soup = BeautifulSoup(html or "", "html.parser")
    blocks = [n for n in soup.find_all("div") if any(_SOURCE_CLASS.search(c or "") for c in (n.get("class") or []))]
    text = raw_markdown or soup.get_text("\n")

    has_traceback = bool(_TRACEBACK.search(text))
    has_repl = bool(_REPL_PROMPT.search(text))
    runnable = bool(langs) and any(l not in _NON_CODE_LANGS for l in langs) or has_repl or has_traceback

    return ReportShape(
        langs=langs,
        code_block_count=len(blocks) or len(langs),
        has_traceback=has_traceback,
        has_repl_session=has_repl,
        has_runnable_repro=runnable,
        body_chars=len(text),
    )


def issue_page_url(project: str, issue_no: int) -> str:
    """project 形如 `pallets/flask`。"""
    return f"https://github.com/{project}/issues/{issue_no}"
