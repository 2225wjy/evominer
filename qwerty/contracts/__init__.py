"""M3 契约注入与符号执行子系统。负责人：成员3。

当前导出契约模板库、libcst 注入器、crosshair 子进程执行器、反例最小化、
verdict 判定，以及带预算、断点续跑与去重的 Qwerty finding 持久化流水线；
已知缺陷夹具由后续切片补齐。
"""

from .injector import (
    DEFAULT_ALIAS,
    ContractInjectionError,
    inject_source,
    write_instrumented_copy,
)
from .hunt import (
    HuntError,
    HuntOutcome,
    HuntResult,
    hunt,
)
from .minimize import (
    MinimalRepro,
    MinimizationError,
    ParsedInvocation,
    extract_invocation,
    minimize_counterexample,
)
from .package import PackageContext, package_context
from .runner import (
    Counterexample,
    CrosshairStatus,
    ExecutionResult,
    build_crosshair_command,
    parse_counterexamples,
    run_crosshair,
)
from .templates import (
    ORIGIN_CONFIDENCE,
    ContractCandidate,
    ContractKind,
    ContractOrigin,
    FunctionContracts,
    extract_function_contracts,
)
from .verdict import (
    VerdictDecision,
    VerdictError,
    decide_verdict,
    finding_fingerprint,
)

__all__ = [
    "DEFAULT_ALIAS",
    "ORIGIN_CONFIDENCE",
    "ContractCandidate",
    "ContractInjectionError",
    "ContractKind",
    "ContractOrigin",
    "Counterexample",
    "CrosshairStatus",
    "ExecutionResult",
    "FunctionContracts",
    "HuntError",
    "HuntOutcome",
    "HuntResult",
    "MinimalRepro",
    "MinimizationError",
    "PackageContext",
    "ParsedInvocation",
    "VerdictDecision",
    "VerdictError",
    "build_crosshair_command",
    "decide_verdict",
    "extract_invocation",
    "extract_function_contracts",
    "finding_fingerprint",
    "hunt",
    "inject_source",
    "minimize_counterexample",
    "package_context",
    "parse_counterexamples",
    "run_crosshair",
    "write_instrumented_copy",
]
