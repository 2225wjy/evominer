"""把 crosshair 运行结果判定为可入库的 verdict（M3 任务 4）。

判定是保守的证据分级规则，不把“违反了一条自动生成的契约”直接等同于
上游真 bug：

- ``timeout`` / ``tool_limitation`` → ``tool_limitation``（高置信度）；
- 契约谓词自身求值出错，或命中的是低置信度 docstring 规则 → ``bad_contract``；
- 显式 assert 在满足前置条件的输入上抛出 AssertionError → ``real_bug``（高）；
- 类型注解返回值契约被违反、或显式前置契约下的函数体异常 → ``real_bug``
  （中；类型提示可能滞后于实现，仍需人工复核）；
- 同一项目、函数、契约谓词与最小调用再次出现 → ``duplicate``（高）。

``execution_error`` 是环境/导入/执行器问题，不是函数缺陷，因此抛
``VerdictError`` 让调用方修复运行环境，而不是写入误导性的 finding。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..types import Confidence, Verdict
from .minimize import MinimizationError, extract_invocation
from .runner import Counterexample, ExecutionResult
from .templates import ContractCandidate

__all__ = [
    "VerdictError",
    "VerdictDecision",
    "finding_fingerprint",
    "decide_verdict",
]

_PRECONDITION: re.Pattern[str] = re.compile(r"\bpre[-_ ]?condition\b", re.IGNORECASE)
_POSTCONDITION: re.Pattern[str] = re.compile(r"\bpost[-_ ]?condition\b", re.IGNORECASE)
_CONFIDENCE_RANK: dict[Confidence, int] = {"low": 0, "medium": 1, "high": 2}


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


def _judge(counterexample: Counterexample, contract: ContractCandidate) -> tuple[Verdict, Confidence, str]:
    message = counterexample.message
    lower = message.casefold()
    label = _contract_label(contract)

    if "error while evaluating" in lower and ("condition" in lower or "contract" in lower):
        return (
            "bad_contract",
            "high",
            f"{label} 在求值时自身报错，应修正契约谓词而不是归因于实现。",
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
) -> tuple[VerdictDecision, ...]:
    """把一次 :class:`ExecutionResult` 转换为零条或多条 verdict。

    - ``no_counterexample`` 返回空元组：没有 finding 可写；
    - ``timeout`` / ``tool_limitation`` 返回一条 ``tool_limitation``；
    - ``execution_error`` 或不自洽的 ``counterexample`` 结果抛 ``VerdictError``；
    - 每个 ``error`` 反例分别判定，并按 ``existing_fingerprints`` 与本批次内
      已见摘要标出 ``duplicate``。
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
        verdict, confidence, reason = _judge(counterexample, contract)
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
