"""把 crosshair 运行结果判定为可入库的 verdict（M3 任务 4）。

判定是保守的证据分级规则，不把“违反了一条自动生成的契约”直接等同于
上游真 bug：

- ``timeout`` / ``tool_limitation`` → ``tool_limitation``（高置信度）；
- 契约谓词自身求值出错、含 NUL 控制字符的无效域输入、函数自身显式
  ``raise`` 的正常校验异常、私有辅助函数或低置信度 docstring 命中 →
  ``bad_contract``；
- 显式 assert 在满足前置条件的输入上抛出 AssertionError → ``real_bug``（高）；
- 类型注解返回值契约被违反、或显式前置契约下的函数体异常 → ``real_bug``
  （中；类型提示可能滞后于实现，仍需人工复核）；
- 同一项目、函数、契约谓词与最小调用再次出现 → ``duplicate``（高）。

``execution_error`` 是环境/导入/执行器问题，不是函数缺陷，因此抛
``VerdictError`` 让调用方修复运行环境，而不是写入误导性的 finding。
"""

from __future__ import annotations

import hashlib
import ast
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..types import Confidence, Verdict
from .minimize import MinimizationError, extract_invocation
from .runner import Counterexample, ExecutionResult
from .templates import ContractCandidate

__all__ = [
    "FunctionSemantics",
    "VerdictError",
    "VerdictDecision",
    "analyze_function_semantics",
    "finding_fingerprint",
    "decide_verdict",
]

_PRECONDITION: re.Pattern[str] = re.compile(r"\bpre[-_ ]?condition\b", re.IGNORECASE)
_POSTCONDITION: re.Pattern[str] = re.compile(r"\bpost[-_ ]?condition\b", re.IGNORECASE)
_CONFIDENCE_RANK: dict[Confidence, int] = {"low": 0, "medium": 1, "high": 2}
_EXCEPTION_PREFIX: re.Pattern[str] = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_.]*)\s*:"
)


class VerdictError(ValueError):
    """运行结果不足以形成 finding 时抛出。"""


@dataclass(frozen=True)
class VerdictDecision:
    """一条反例（或工具限制）的判定结果与可审计理由。"""

    verdict: Verdict
    confidence: Confidence
    reason: str
    contract: ContractCandidate | None = None
    fingerprint: str | None = None


@dataclass(frozen=True)
class FunctionSemantics:
    """从原函数 AST 提取、可用于假阳性收敛的最小语义证据。"""

    function_name: str
    explicit_raise_types: frozenset[str]
    is_private: bool


def _exception_ref_name(expression: ast.expr | None) -> str | None:
    if isinstance(expression, ast.Call):
        expression = expression.func
    if isinstance(expression, ast.Name):
        return expression.id
    if isinstance(expression, ast.Attribute):
        return expression.attr
    return None


def analyze_function_semantics(
    source: str | None,
    function_name: str | None,
) -> FunctionSemantics:
    """收集目标函数自身显式 ``raise`` 的异常类型并标记私有函数。

    只遍历该函数体自身的节点，不把嵌套函数/类中的 raise 错算到外层；
    源码缺失或语法错误时退化为空证据，不阻塞已有判定。
    """
    name = (function_name or "").rsplit(".", 1)[-1]
    short = name.rsplit(".", 1)[-1]
    is_private = short.startswith("_")
    if not source or not short:
        return FunctionSemantics(name, frozenset(), is_private)
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return FunctionSemantics(name, frozenset(), is_private)
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == short
    ]
    raised: set[str] = set()
    for definition in definitions:
        pending: list[ast.AST] = list(definition.body)
        while pending:
            node = pending.pop()
            # 嵌套定义是独立函数单元，不能把其中的 raise 归到外层目标。
            if isinstance(
                node,
                (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
            ):
                continue
            if isinstance(node, ast.Raise):
                raised_name = _exception_ref_name(node.exc)
                if raised_name is not None:
                    raised.add(raised_name)
            pending.extend(ast.iter_child_nodes(node))
    return FunctionSemantics(name, frozenset(raised), is_private)


def _exception_type_from_message(message: str) -> str | None:
    matched = _EXCEPTION_PREFIX.match(message)
    if matched is None:
        return None
    return matched.group(1).rsplit(".", 1)[-1]


def _contains_nul_payload(message: str) -> bool:
    lower = message.casefold()
    return "\x00" in message or "\\x00" in lower or "\\u0000" in lower


def finding_fingerprint(
    project: str,
    counterexample: Counterexample,
    contract: ContractCandidate | None = None,
) -> str:
    """生成重复 finding 的稳定摘要。

    优先使用规范化调用表达式，使 ``f(1, 0)`` 与 ``f( 1, 0 )`` 得到同一摘要；
    无法解析时退回去除多余空白后的 crosshair 消息。摘要只用于去重，不存原始
    文本的哈希替代品。
    """
    try:
        invocation = extract_invocation(counterexample.message).expression
    except MinimizationError:
        invocation = " ".join(counterexample.message.split())
    parts = (
        project.strip(),
        counterexample.called_function or "",
        "" if contract is None else contract.kind,
        "" if contract is None else " ".join(contract.predicate.split()),
        invocation,
    )
    payload = "\x1f".join(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def _select_contract(
    counterexample: Counterexample,
    contracts: tuple[ContractCandidate, ...],
) -> ContractCandidate:
    if not contracts:
        raise VerdictError("反例缺少候选契约，无法判断违反的是哪条契约")
    message = counterexample.message
    if _PRECONDITION.search(message):
        preferred = [item for item in contracts if item.kind == "require"]
    elif _POSTCONDITION.search(message):
        preferred = [item for item in contracts if item.kind == "ensure"]
    else:
        # crosshair 对 icontract 通常只报告后置条件/函数体失败，前置条件作为
        # 输入假设；有 ensure 时优先归因到它，否则归因到现有最强前置契约。
        preferred = [item for item in contracts if item.kind == "ensure"] or list(contracts)
    pool = preferred or list(contracts)
    return max(pool, key=lambda item: _CONFIDENCE_RANK[item.confidence])


def _contract_label(contract: ContractCandidate) -> str:
    return f"{contract.origin}/{contract.kind} 契约 {contract.predicate!r}（{contract.evidence}）"


def _judge(
    counterexample: Counterexample,
    contract: ContractCandidate,
    semantics: FunctionSemantics,
) -> tuple[Verdict, Confidence, str]:
    message = counterexample.message
    lower = message.casefold()
    label = _contract_label(contract)

    if "error while evaluating" in lower and ("condition" in lower or "contract" in lower):
        return (
            "bad_contract",
            "high",
            f"{label} 在求值时自身报错，应修正契约谓词而不是归因于实现。",
        )

    if _contains_nul_payload(message):
        return (
            "bad_contract",
            "high",
            "反例含 NUL 控制字符，是符号执行在缺少现实域前置约束时生成的无效输入；"
            f"应先收窄前置契约，不能据此把实现判为真 bug：{label}。",
        )

    exception_type = _exception_type_from_message(message)
    if exception_type is not None and exception_type in semantics.explicit_raise_types:
        return (
            "bad_contract",
            "high",
            f"原函数 {semantics.function_name or '目标函数'} 的源码显式 raise "
            f"{exception_type}，反例命中的是函数正常的校验/错误语义；"
            f"自动生成的返回值契约未建模异常路径：{label}。",
        )

    if semantics.is_private:
        return (
            "bad_contract",
            "medium",
            f"{semantics.function_name or '目标函数'} 是私有辅助函数（前导下划线）；"
            f"自动契约反例不构成公开 API 缺陷声明：{label}。",
        )

    explicit_precondition = _PRECONDITION.search(message) is not None
    explicit_postcondition = _POSTCONDITION.search(message) is not None
    if explicit_precondition or (contract.kind == "require" and explicit_postcondition is False and lower.startswith("false")):
        if contract.origin == "docstring":
            return (
                "bad_contract",
                "high",
                f"前置限制来自低置信度自然语言模板：{label}；反例本身可能是合法输入。",
            )
        return (
            "bad_contract",
            "medium",
            f"反例显示前置限制过强或类型契约滞后于实现：{label}。",
        )

    if contract.origin == "docstring":
        return (
            "bad_contract",
            "high" if (explicit_postcondition or contract.kind == "ensure") else "medium",
            f"失败归因到低置信度 docstring 契约：{label}；人工确认前不得作为上游真 bug。",
        )

    if contract.kind == "ensure" or explicit_postcondition:
        if contract.origin == "assert":
            return (
                "real_bug",
                "high",
                f"满足前置条件的调用违反显式可执行后置断言：{label}。",
            )
        return (
            "real_bug",
            "medium",
            f"满足前置条件的调用违反声明式返回值契约：{label}；类型提示也可能滞后于实现，建议人工复核。",
        )

    # 走到这里说明前置契约被 crosshair 当作输入假设且已满足，函数体仍抛错。
    if "AssertionError" in message:
        if contract.origin == "assert":
            return (
                "real_bug",
                "high",
                f"在满足前置契约的输入上触发显式断言失败：{label}。",
            )
        return (
            "real_bug",
            "medium",
            f"在满足前置契约的输入上抛出 AssertionError，需核对相关不变量：{label}。",
        )
    return (
        "real_bug",
        "medium" if contract.origin in {"type_annotation", "assert"} else "low",
        f"在满足前置契约的输入上触发函数体异常：{label}；未发现是契约自身写错的证据。",
    )


def decide_verdict(
    result: ExecutionResult,
    contracts: Sequence[ContractCandidate],
    *,
    project: str = "",
    existing_fingerprints: Iterable[str] = (),
    function_source: str | None = None,
    function_name: str | None = None,
) -> tuple[VerdictDecision, ...]:
    """把一次 :class:`ExecutionResult` 转换为零条或多条 verdict。

    - ``no_counterexample`` 返回空元组：没有 finding 可写；
    - ``timeout`` / ``tool_limitation`` 返回一条 ``tool_limitation``；
    - ``execution_error`` 或不自洽的 ``counterexample`` 结果抛 ``VerdictError``；
    - 每个 ``error`` 反例分别判定，并按 ``existing_fingerprints`` 与本批次内
      已见摘要标出 ``duplicate``。
    - 可选 ``function_source`` / ``function_name`` 提供原函数 AST 证据；
      ``hunt`` 会传入它们，直接调用方不传时保持原有保守规则。
    """
    if result.status == "execution_error":
        raise VerdictError(f"crosshair 执行环境异常，不能生成 finding：{result.stderr[-300:]}")
    if result.status == "timeout":
        return (
            VerdictDecision(
                verdict="tool_limitation",
                confidence="high",
                reason="crosshair 超过墙钟预算被终止，未得到可归因于实现的反例。",
            ),
        )
    if result.status == "tool_limitation":
        return (
            VerdictDecision(
                verdict="tool_limitation",
                confidence="high",
                reason="crosshair 明确报告目标不可检查或构造不受支持，不等于代码存在缺陷。",
            ),
        )
    if result.status == "no_counterexample":
        return ()
    if not result.counterexamples:
        raise VerdictError("status=counterexample 但缺少可解析的反例诊断")

    contract_pool = tuple(contracts)
    called_name = function_name
    if called_name is None and result.counterexamples:
        called_name = result.counterexamples[0].called_function
    semantics = analyze_function_semantics(function_source, called_name)
    seen = set(existing_fingerprints)
    decisions: list[VerdictDecision] = []
    for counterexample in result.counterexamples:
        contract = _select_contract(counterexample, contract_pool)
        fingerprint = finding_fingerprint(project, counterexample, contract)
        if fingerprint in seen:
            decisions.append(
                VerdictDecision(
                    verdict="duplicate",
                    confidence="high",
                    reason=f"同一函数、契约谓词和规范化调用已出现过（摘要 {fingerprint}）。",
                    contract=contract,
                    fingerprint=fingerprint,
                )
            )
            continue
        seen.add(fingerprint)
        verdict, confidence, reason = _judge(counterexample, contract, semantics)
        decisions.append(
            VerdictDecision(
                verdict=verdict,
                confidence=confidence,
                reason=reason,
                contract=contract,
                fingerprint=fingerprint,
            )
        )
    return tuple(decisions)
