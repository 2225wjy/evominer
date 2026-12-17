r"""`is_bugfix` 判定：全组唯一的缺陷修复提交分类器。

课程要求统计 bug-fix commit 占比，这个判定直接决定第 6 章的核心数字，所以规则必须
可回溯、可审计：每条规则有名字，`judge()` 返回命中的规则，报告里可以抽样人工复核
精确率，而不是给一个黑箱比例。

## 四个明确的取舍（报告 4.1 照抄）

1. **只看标题行**。commit body 经常引用他人话语、粘贴报错日志或包含 "fix" 的
   无关文本，全文匹配会显著抬高假阳性。
2. **缺陷名允许词形变化**。早期版本用 `\b(?:...)\b` 整词匹配，实测漏掉了
   `issues` / `errors` / `crashes` 等复数与派生形式（flask 里 "Fix mutability issues
   with headers input types" 被判为非缺陷）。现改为 `\b(?:...)\w*`。
3. **裸 `Fix <行为描述>` 单独作为弱规则**。像 "Fix IPv6 server name parsing" 这种
   不含缺陷名词的真修复很多（实测占 flask 非合并提交的 12.7% 走零命中），但
   "fix docs ref" / "fix ruff findings" 也在这里。所以弱规则只在**没有任何维护类
   词汇**时才生效，且报告里要单独统计"仅靠弱规则命中"的条数。
4. **typo、格式、文档、lint、依赖升级不算缺陷修复**。本项目统计的是可能影响
   正确性的变更。

排除词分两级，这是本模块唯一的复杂度来源：
- `absolute`：连强规则也否决（`fix: bump ...` 类依赖升级、typo/格式、fixture）；
- `weak-only`：只否决裸 fix 弱规则，不影响 "Fix error message in docs" 这种强命中。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 缺陷名：与 fix 类动词同现即判定为缺陷修复
_DEFECT = (
    r"bug|issue|crash|error|exception|fault|defect|regression|bugfix|hotfix"
    r"|leak|race|deadlock|hang|segfault|overflow|underflow|off[- ]by[- ]one"
    r"|null|none ?type|unbound|undefined|incorrect|wrong|invalid|broken"
    r"|fail(s|ure|ing|ed)?|misbehav|misfunction|malfunction|panic|traceback"
    r"|assertion|timeout|stale|inconsistent|corrupt|silent|unhandled"
)
_FIX_VERB = r"fix(?:es|ed|ing)?|repair|resolve[sd]?|correct|address|patch|handle"

# 只给弱规则用的"裸 fix 开头"，不与其他词共现要求
_BARE_FIX = r"^\s*(?:fix|fixes|fixed|bugfix|hotfix)\b"

_RULE_SOURCES: tuple[tuple[str, str], ...] = (
    # Conventional Commits 的类型前缀，最强信号
    ("cc-fix-prefix", r"^\s*(?:fix|hotfix|bugfix)\s*(?:\([^)]*\))?\s*[!:]"),
    # Git 原生 fixup!/squash! 是自我修正，通常针对上一个缺陷提交
    ("fixup-marker", r"^\s*(?:fixup|squash)!\s"),
    # 动词 + 缺陷名同现
    ("verb-defect", rf"\b(?:{_FIX_VERB})\b[^\n]{{0,60}}?\b(?:{_DEFECT})\w*"),
    # 缺陷名 + 动词同现（倒装写法）
    ("defect-verb", rf"\b(?:{_DEFECT})\w*\b[^\n]{{0,40}}?\b(?:{_FIX_VERB})\b"),
    # 明确的重现/回滚：处理已上线的缺陷
    ("revert", r"^\s*revert\b|\brevert(?:s|ed|ing)?\b[^\n]{0,40}\b(?:to\s+#?\d|the\s+previous|back)"),
    # "avoid/prevent X" 里 X 是缺陷名
    ("prevent-defect", rf"\b(?:avoid|prevent|stop|guard\s+against)\b[^\n]{{0,40}}?\b(?:{_DEFECT})\w*"),
    # 关联 issue 的收尾语，说明这次提交是在关闭一个缺陷单
    ("closes-issue", r"\bcloses?\s+#\d+|\bfixes?\s+#\d+"),
    # 弱规则：裸 fix 开头，需无维护类词汇才生效
    ("bare-fix-imperative", _BARE_FIX),
)

# (规则名, 正则, 作用域) —— 作用域 absolute 连强规则也否决，weak-only 只否决裸 fix
_EXCLUDE_SOURCES: tuple[tuple[str, str, str], ...] = (
    # 注意：不需要 prefix/suffix/infix 这类排除项。所有 fix 模式都以 \b 锚定，
    # "prefix" 内部的 fix 前没有词边界，本来就命中不了；早期版本加了这条反而
    # 误杀了 "fix(werkzeug): respect ProxyFix x-prefix count" 这类真修复。
    ("fixture", r"\bfixtures?\b", "absolute"),
    ("dependency-chore",
     r"\bfix\b[^\n]{0,30}\b(?:dependenc\w+|requirements\.txt|version\s+bump|bump|pin\b)", "absolute"),
    ("style-chore",
     r"\bfix\b[^\n]{0,30}\b(?:typo|formatting|lint|whitespace|indent|spelling|style)", "absolute"),
    ("ci-chore",
     r"\bfix\b[^\n]{0,30}\b(?:ci|workflow|action|build|pipeline|test\s+(?:suite|flake))", "absolute"),
    # 以下只影响裸 fix 弱规则
    ("doc-chore",
     r"\b(?:docs?|documentation|readme|changelog|wording|comments?|links?|urls?|badges?"
     r"|screenshot|gifs?|examples?)\b", "weak-only"),
    ("lint-chore",
     r"\b(?:lint\w*|ruff|flake8|codespell|pyupgrade|mypy|isort|black|formatting?|typing"
     r"|whitespace|indent\w*|findings|pyright)\b", "weak-only"),
    ("test-chore",
     r"\btest[_A-Za-z0-9]*\b|\btest suite\b|\bflaky tests?\b|\badd tests?\b", "weak-only"),
    ("packaging-chore",
     r"\b(?:manifest|py\.typed|dependabot|tox\.ini|setup\.py|setup\.cfg|pyproject\.toml"
     r"|\.github|workflows?|constraints?|wheel|sdist)\b", "weak-only"),
    ("scope-prefix", r"^\s*(?:chore|ci|build|test|docs|style|refactor|perf)\s*[!:]", "weak-only"),
)

RULES = tuple((name, re.compile(p, re.IGNORECASE)) for name, p in _RULE_SOURCES)
EXCLUDES = tuple((name, re.compile(p, re.IGNORECASE), scope) for name, p, scope in _EXCLUDE_SOURCES)

RULE_NAMES = tuple(name for name, _ in RULES)
EXCLUDE_NAMES = tuple(name for name, _, _ in EXCLUDES)
WEAK_RULE = "bare-fix-imperative"


@dataclass(frozen=True)
class BugfixJudgement:
    """判定结果。`matched` / `excluded_by` 保留规则名，报告可抽样复核。"""

    is_bugfix: bool
    matched: tuple[str, ...]
    excluded_by: tuple[str, ...]
    subject: str

    @property
    def strong_only(self) -> bool:
        """是否由强规则（非裸 fix）判定 —— 报告里要分开统计可信度。"""
        return any(m != WEAK_RULE for m in self.matched)


def subject_of(message: str) -> str:
    """取第一个非空行；空信息返回空串而不是抛错。"""
    for line in (message or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def judge(message: str) -> BugfixJudgement:
    subject = subject_of(message)
    if not subject:
        return BugfixJudgement(False, (), (), subject)

    matched = tuple(name for name, rx in RULES if rx.search(subject))
    absolute = tuple(name for name, rx, scope in EXCLUDES if scope == "absolute" and rx.search(subject))
    weak_only = tuple(name for name, rx, scope in EXCLUDES if scope == "weak-only" and rx.search(subject))

    strong = [m for m in matched if m != WEAK_RULE]

    if absolute:
        # 绝对排除优先于任何命中：依赖升级 / typo / CI 即便写成 "fix: ..." 也不是代码缺陷
        return BugfixJudgement(False, matched, absolute, subject)

    if strong:
        # 强命中不受 weak-only 排除项影响（"Fix error message in docs example" 仍是缺陷修复）
        return BugfixJudgement(True, matched, (), subject)

    if WEAK_RULE in matched:
        if weak_only:
            return BugfixJudgement(False, matched, weak_only, subject)
        return BugfixJudgement(True, matched, (), subject)

    return BugfixJudgement(False, matched, (), subject)


def is_bugfix(message: str) -> bool:
    return judge(message).is_bugfix


def rule_manifest() -> tuple[tuple[str, str, str], ...]:
    """导出规则清单 (名称, 正则原文, 作用域)，供报告附录引用，避免文档与代码漂移。"""
    return tuple((name, pat, "match") for name, pat in _RULE_SOURCES) + _EXCLUDE_SOURCES
