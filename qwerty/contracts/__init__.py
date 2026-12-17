"""M3 契约注入与符号执行子系统。负责人：成员3。

当前导出首批可用的契约模板库与 libcst 注入器；crosshair 执行、反例最小化
及 Qwerty finding 持久化由后续切片补齐。
"""

from .injector import (
    DEFAULT_ALIAS,
    ContractInjectionError,
    inject_source,
    write_instrumented_copy,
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
    "FunctionContracts",
    "extract_function_contracts",
    "inject_source",
    "write_instrumented_copy",
]
