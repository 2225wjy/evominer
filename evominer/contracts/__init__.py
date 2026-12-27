"""M3 契约注入与符号执行子系统。负责人：成员3。

当前导出契约模板库、libcst 注入器、crosshair 子进程执行器、反例最小化、
verdict 判定、带预算/断点续跑/去重的 Finding 记录持久化流水线，以及三枚
确定性已知缺陷夹具的真实回归报告。
"""

from .benchmarks import (
    BenchmarkReport,
    FixtureCheck,
    FixtureSpec,
    load_fixture_specs,
    render_markdown,
    run_fixture_suite,
)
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
    FunctionSemantics,
    VerdictDecision,
    VerdictError,
    analyze_function_semantics,
    decide_verdict,
    finding_fingerprint,
)

__all__ = [
    "DEFAULT_ALIAS",
    "ORIGIN_CONFIDENCE",
    "BenchmarkReport",
    "ContractCandidate",
    "ContractInjectionError",
    "ContractKind",
    "ContractOrigin",
    "Counterexample",
    "CrosshairStatus",
    "ExecutionResult",
    "FixtureCheck",
    "FixtureSpec",
    "FunctionSemantics",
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
    "analyze_function_semantics",
    "build_crosshair_command",
    "decide_verdict",
    "extract_invocation",
    "extract_function_contracts",
    "finding_fingerprint",
    "hunt",
    "inject_source",
    "load_fixture_specs",
    "minimize_counterexample",
    "package_context",
    "parse_counterexamples",
    "render_markdown",
    "run_crosshair",
    "run_fixture_suite",
    "write_instrumented_copy",
]
