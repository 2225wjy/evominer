"""M3 确定性夹具回归：三个已知缺陷跑通真实契约平台。

夹具清单、预期契约来源、verdict、置信度、最小调用与异常类型保存在
``evominer/contracts/fixtures/manifest.json``。每次运行都把夹具复制到新的
临时仓库并使用新的 SQLite 数据库，因此不会污染课程项目的 ``data/``，也不会
把人工缺陷误记为真实开源项目 finding。
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, get_args

from ..store import EvidenceStore
from ..types import CandidateFunction, Confidence, Finding, Verdict
from .injector import DEFAULT_ALIAS
from .minimize import minimize_counterexample
from .runner import run_crosshair
from .templates import extract_function_contracts
from .hunt import HuntResult, hunt

__all__ = [
    "FixtureSpec",
    "FixtureCheck",
    "BenchmarkReport",
    "load_fixture_specs",
    "run_fixture_suite",
    "render_markdown",
]

_FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
_MANIFEST = _FIXTURE_DIR / "manifest.json"
_SENTINEL = "__EVOMINER_FIXTURE_EXCEPTION__"
_EVAL_LINE = re.compile(r"^eval\((?P<literal>.+), _namespace\)$")


@dataclass(frozen=True)
class FixtureSpec:
    """一条人工构造缺陷的预期基线。"""

    id: str
    category: str
    module: str
    function: str
    verdict: Verdict
    confidence: Confidence
    contract_kind: str
    contract_origin: str
    contract_src: str
    minimal_invocation: str
    exception: str
    defect: str


@dataclass(frozen=True)
class FixtureCheck:
    """一条夹具的预期与实测对比。"""

    id: str
    category: str
    module: str
    function: str
    passed: bool
    expected_invocation: str
    observed_invocation: str | None
    expected_exception: str
    observed_exception: str | None
    expected_verdict: str
    observed_verdict: str | None
    expected_confidence: str
    observed_confidence: str | None
    expected_contract_src: str
    observed_contract_src: str | None
    detail: str = ""


@dataclass(frozen=True)
class BenchmarkReport:
    """一次完整夹具回归的不可变报告。"""

    checks: tuple[FixtureCheck, ...]
    tool_versions: dict[str, str]

    @property
    def passed_count(self) -> int:
        return sum(1 for item in self.checks if item.passed)

    @property
    def all_passed(self) -> bool:
        return bool(self.checks) and self.passed_count == len(self.checks)

    @property
    def execution_error_details(self) -> tuple[str, ...]:
        return tuple(
            item.detail
            for item in self.checks
            if not item.passed and "execution_error" in item.detail
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "all_passed": self.all_passed,
            "passed_count": self.passed_count,
            "total": len(self.checks),
            "tool_versions": dict(self.tool_versions),
            "checks": [asdict(item) for item in self.checks],
        }


def load_fixture_specs(manifest_path: str | os.PathLike[str] | None = None) -> tuple[FixtureSpec, ...]:
    """读取并校验夹具清单；schema 或字段缺失会明确报错。"""
    path = Path(manifest_path) if manifest_path is not None else _MANIFEST
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取夹具清单 {path}：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"夹具清单根节点必须是对象：{path}")
    if payload.get("schema") != 1:
        raise ValueError(f"不支持的夹具清单 schema：{payload.get('schema')!r}")
    raw_fixtures = payload.get("fixtures")
    if not isinstance(raw_fixtures, list) or not raw_fixtures:
        raise ValueError(f"夹具清单 {path} 的 fixtures 必须是非空列表")
    specs: list[FixtureSpec] = []
    required = set(FixtureSpec.__dataclass_fields__)
    valid_verdicts = set(get_args(Verdict))
    valid_confidences = set(get_args(Confidence))
    for index, raw in enumerate(raw_fixtures):
        if not isinstance(raw, dict):
            raise ValueError(f"夹具清单第 {index} 项必须是对象")
        fixture_id = raw.get("id", f"<index {index}>")
        missing = required - set(raw)
        if missing:
            raise ValueError(f"夹具 {fixture_id} 缺少字段：{sorted(missing)}")
        if not isinstance(raw["id"], str) or not raw["id"].strip():
            raise ValueError(f"夹具清单第 {index} 项的 id 必须是非空字符串")
        if not isinstance(raw["verdict"], str) or raw["verdict"] not in valid_verdicts:
            raise ValueError(
                f"夹具 {fixture_id} 的 verdict={raw['verdict']!r} 不在 {sorted(valid_verdicts)}"
            )
        if not isinstance(raw["confidence"], str) or raw["confidence"] not in valid_confidences:
            raise ValueError(
                f"夹具 {fixture_id} 的 confidence={raw['confidence']!r} 不在 "
                f"{sorted(valid_confidences)}"
            )
        specs.append(FixtureSpec(**{name: raw[name] for name in required}))
    ids = [item.id for item in specs]
    if len(ids) != len(set(ids)):
        raise ValueError("夹具 id 必须唯一")
    return tuple(specs)


_SCRIPT_WORKER = r"""
import json
import sys

script = sys.stdin.read()
sentinel = "__EVOMINER_FIXTURE_EXCEPTION__"
try:
    exec(compile(script, "<evominer-fixture-repro>", "exec"), {})
except BaseException as exc:
    print(sentinel + json.dumps({"exception": type(exc).__name__, "message": str(exc)[:300]}))
else:
    print(sentinel + json.dumps({"exception": "<return>", "message": ""}))
"""


def _observe_script_exception(script: str, python_executable: str | os.PathLike[str]) -> str:
    env = os.environ.copy()
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    try:
        completed = subprocess.run(
            [os.fspath(python_executable), "-c", _SCRIPT_WORKER],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "<timeout>"
    except OSError as exc:
        return f"<launch-error:{type(exc).__name__}>"
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(_SENTINEL):
            try:
                value = json.loads(line[len(_SENTINEL):])
                return str(value.get("exception", "<missing>"))
            except json.JSONDecodeError:
                return "<bad-worker-json>"
    return "<no-worker-result>"


def _script_invocation(script: str) -> str | None:
    lines = script.splitlines()
    if len(lines) != 4:
        return None
    matched = _EVAL_LINE.match(lines[3])
    if matched is None:
        return None
    try:
        value = ast.literal_eval(matched.group("literal"))
    except (SyntaxError, ValueError):
        return None
    return value if isinstance(value, str) else None


def _function_lineno(source: str, name: str) -> int:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node.lineno
    raise ValueError(f"夹具源码中找不到函数 {name}")


def run_fixture_suite(
    *,
    python_executable: str | os.PathLike[str] | None = None,
    timeout_seconds: float = 45.0,
    per_condition_timeout: float = 10.0,
) -> BenchmarkReport:
    """在全新临时仓库中运行三枚夹具，返回逐项对比报告。

    使用真实 ``hunt`` 默认 runner/minimizer（即 crosshair、icontract 与隔离
    子进程），不传 fake。调用环境若不能加载原生依赖，报告会把对应项标为
    ``execution_error``，由调用方决定跳过或失败，不会伪造通过。
    """
    specs = load_fixture_specs()
    executable = python_executable if python_executable is not None else sys.executable
    runner = run_crosshair
    minimizer = minimize_counterexample
    if python_executable is not None:
        runner = partial(run_crosshair, python_executable=python_executable)
        minimizer = partial(minimize_counterexample, python_executable=python_executable)
    with tempfile.TemporaryDirectory(prefix="evominer-fixture-suite-") as temporary:
        root = Path(temporary)
        repo = root / "repo"
        repo.mkdir()
        rows: list[CandidateFunction] = []
        sources: dict[str, str] = {}
        for index, spec in enumerate(specs):
            source_path = _FIXTURE_DIR / spec.module
            shutil.copyfile(source_path, repo / spec.module)
            source = source_path.read_text(encoding="utf-8")
            sources[spec.module] = source
            rows.append(
                CandidateFunction(
                    project="evominer/fixture-suite",
                    path=spec.module,
                    func_name=spec.function,
                    lineno=_function_lineno(source, spec.function),
                    cyclomatic=2,
                    max_depth=1,
                    has_type_hints=True,
                    pattern_hits=(),
                    executed_at_runtime=True,
                    score=float(len(specs) - index),
                )
            )

        run_id = "m3-fixture-suite"
        with EvidenceStore(root / "evidence.db") as store:
            store.candidate_functions(rows)
            result: HuntResult = hunt(
                store,
                "evominer/fixture-suite",
                repo,
                run_id=run_id,
                output_root=root / "contracts_out",
                timeout_seconds=timeout_seconds,
                per_condition_timeout=per_condition_timeout,
                minimization_timeout_seconds=15.0,
                runner=runner,
                minimizer=minimizer,
            )
            findings = {item.func_name: item for item in store.findings(run_id)}
            run_row = store.conn.execute(
                "SELECT tool_versions FROM analysis_run WHERE run_id = ?", (run_id,)
            ).fetchone()
            tool_versions = json.loads(run_row["tool_versions"]) if run_row else {}

        checks: list[FixtureCheck] = []
        for spec in specs:
            source = sources[spec.module]
            blocks = extract_function_contracts(source, func_name=spec.function)
            candidates = blocks[0].contracts if blocks else ()
            declared = [
                item
                for item in candidates
                if item.render_decorator(DEFAULT_ALIAS) == spec.contract_src
                and item.kind == spec.contract_kind
                and item.origin == spec.contract_origin
            ]
            outcome = next(
                (item for item in result.outcomes if item.func_name == spec.function),
                None,
            )
            finding: Finding | None = findings.get(spec.function)
            observed_invocation = _script_invocation(finding.counterexample) if finding else None
            observed_exception = (
                _observe_script_exception(finding.counterexample, executable) if finding else None
            )

            mismatches: list[str] = []
            if not declared:
                mismatches.append("模板未提取到预期来源/谓词的契约")
            if outcome is None:
                mismatches.append("hunt 没有产出该候选的 outcome")
            elif outcome.status != "saved":
                mismatches.append(f"hunt status={outcome.status}: {outcome.detail}")
            if finding is None:
                mismatches.append("finding 未持久化该夹具")
            else:
                if finding.verdict != spec.verdict:
                    mismatches.append(f"verdict 期望 {spec.verdict} 实际 {finding.verdict}")
                if finding.confidence != spec.confidence:
                    mismatches.append(
                        f"confidence 期望 {spec.confidence} 实际 {finding.confidence}"
                    )
                if finding.contract_src != spec.contract_src:
                    mismatches.append("持久化 contract_src 与预期不一致")
            if observed_invocation != spec.minimal_invocation:
                mismatches.append(
                    f"最小调用期望 {spec.minimal_invocation!r} 实际 {observed_invocation!r}"
                )
            if observed_exception != spec.exception:
                mismatches.append(
                    f"复现异常期望 {spec.exception} 实际 {observed_exception}"
                )
            checks.append(
                FixtureCheck(
                    id=spec.id,
                    category=spec.category,
                    module=spec.module,
                    function=spec.function,
                    passed=not mismatches,
                    expected_invocation=spec.minimal_invocation,
                    observed_invocation=observed_invocation,
                    expected_exception=spec.exception,
                    observed_exception=observed_exception,
                    expected_verdict=spec.verdict,
                    observed_verdict=finding.verdict if finding else None,
                    expected_confidence=spec.confidence,
                    observed_confidence=finding.confidence if finding else None,
                    expected_contract_src=spec.contract_src,
                    observed_contract_src=finding.contract_src if finding else None,
                    detail="；".join(mismatches) if mismatches else spec.defect,
                )
            )
        return BenchmarkReport(checks=tuple(checks), tool_versions=tool_versions)


def render_markdown(report: BenchmarkReport) -> str:
    """把实测报告渲染为报告附录可直接引用的 Markdown 表格。"""
    lines = [
        "# M3 已知缺陷夹具回归",
        "",
        "> 以下模块为人工构造的确定性验证夹具，不属于真实开源项目缺陷，不能作为上游 issue 提交。",
        "",
        "| 夹具 | 类别 | 目标 | 最小复现 | 实际异常 | verdict / 置信度 | 结果 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in report.checks:
        verdict = (
            f"{item.observed_verdict} / {item.observed_confidence}"
            if item.observed_verdict
            else "未产出"
        )
        lines.append(
            f"| {item.id} | {item.category} | `{item.module}:{item.function}` | "
            f"`{item.observed_invocation or '—'}` | {item.observed_exception or '—'} | "
            f"{verdict} | {'通过' if item.passed else '失败'} |"
        )
    lines.extend(
        [
            "",
            f"汇总：**{report.passed_count}/{len(report.checks)} 通过**。",
            "",
            "工具版本：`"
            + "`, `".join(f"{key}={value}" for key, value in sorted(report.tool_versions.items()))
            + "`。",
            "",
        ]
    )
    return "\n".join(lines)
