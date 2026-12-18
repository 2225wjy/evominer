"""M3 契约注入与符号执行子系统。负责人：成员3。

当前导出契约模板库、libcst 注入器与 crosshair 子进程执行器；反例最小化、
verdict 判定及 Qwerty finding 持久化由后续切片补齐。
"""

from .injector import (
    DEFAULT_ALIAS,
    ContractInjectionError,
    inject_source,
    write_instrumented_copy,
)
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
    "build_crosshair_command",
    "extract_function_contracts",
    "inject_source",
    "parse_counterexamples",
    "run_crosshair",
    "write_instrumented_copy",
]
