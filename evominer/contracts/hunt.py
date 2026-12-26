"""M3 缺陷检测流水线：候选排序 → 注入 → 求解 → 最小化 → 判定 → 入库。

入口 :func:`hunt` 只读 M2 写入的 ``candidate_function``，按 ``score`` 降序
消耗调用方给定的候选预算；契约只会注入到 ``contracts_out/`` 下的源码副本。
得到反例后依次执行最小化与 verdict 判定，并通过既有
``EvidenceStore.add_finding()`` 写入冻结的 ``finding`` 表。

为了支持断点重跑，每个 ``run_id`` 在输出目录保存一个 JSON 检查点，记录已经
处理过的候选及每条结果。检查点不属于数据库 schema，也不能替代数据库中的
finding 事实：即使换一个 ``run_id`` 重跑，流水线仍会从数据库里已有 finding
重建稳定摘要并抑制同根因重复入库。
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from ..store import EvidenceStore
from ..types import CandidateFunction, Confidence, Finding, Verdict
from .injector import (
    DEFAULT_ALIAS,
    ContractInjectionError,
    write_instrumented_copy,
)
from .minimize import (
    MinimalRepro,
    MinimizationError,
    minimize_counterexample,
)
from .package import PackageContext, package_context
from .runner import Counterexample, ExecutionResult, run_crosshair
from .templates import extract_function_contracts
from .verdict import VerdictError, decide_verdict

__all__ = [
    "HuntError",
    "HuntOutcome",
    "HuntResult",
    "hunt",
]

HuntStatus = Literal[
    "saved",
    "duplicate",
    "no_counterexample",
    "tool_limitation",
    "no_contracts",
    "execution_error",
    "source_error",
    "verdict_error",
    "minimization_error",
]

_CHECKPOINT_SCHEMA = 1
_PROJECT_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_SAFE_RUN_ID = re.compile(r"[^A-Za-z0-9_.-]+")
_MODULE_HASH_PREFIX = "# evominer-module-sha256: "
_EVAL_LINE = re.compile(r"^eval\((?P<literal>.+), _namespace\)$")


class HuntError(ValueError):
    """流水线参数、候选表或检查点损坏时抛出。"""


@dataclass(frozen=True)
class HuntOutcome:
    """一个候选产生的一条可审计结果。

    同一候选可能产生多条反例，因此可能对应多条 outcome；断点状态却以候选
    身份为粒度，只在整套结果写完后标记为已处理。
    """

    path: str
    func_name: str
    lineno: int
    score: float
    status: HuntStatus
    detail: str = ""
    verdict: Verdict | None = None
    confidence: Confidence | None = None
    fingerprint: str | None = None
    finding_id: int | None = None


@dataclass(frozen=True)
class HuntResult:
    """一次 hunt 调用的结果；包含检查点中此前已处理的 outcomes。"""

    run_id: str
    project: str
    candidates_total: int
    evaluated_now: int
    skipped_from_checkpoint: int
    outcomes: tuple[HuntOutcome, ...]
    checkpoint_path: Path

    @property
    def saved_outcomes(self) -> tuple[HuntOutcome, ...]:
        return tuple(item for item in self.outcomes if item.status == "saved")

    @property
    def finding_ids(self) -> tuple[int, ...]:
        return tuple(
            item.finding_id
            for item in self.outcomes
            if item.status == "saved" and item.finding_id is not None
        )

    @property
    def saved_count(self) -> int:
        return len(self.finding_ids)


def _validate_budget(budget: int | None) -> int | None:
    if budget is None:
        return None
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
        raise ValueError(f"budget 必须是非负整数或 None，收到 {budget!r}")
    return budget


def _tool_versions() -> dict[str, str]:
    versions = {"python": ".".join(map(str, sys.version_info[:3]))}
    for distribution, label in (
        ("libcst", "libcst"),
        ("icontract", "icontract"),
        ("crosshair-tool", "crosshair-tool"),
        ("z3-solver", "z3-solver"),
    ):
        try:
            versions[label] = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            versions[label] = "absent"
    return versions


def _project_key(project: str) -> str:
    cleaned = _PROJECT_UNSAFE.sub("__", project).strip("._")
    return cleaned or "project"


def _default_run_id() -> str:
    return "hunt-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _checkpoint_path(output_root: Path, project: str, run_id: str) -> Path:
    safe_run = _SAFE_RUN_ID.sub("_", run_id).strip("._")[:80] or "run"
    return output_root / _project_key(project) / f"hunt-{safe_run}.json"


def _candidate_key(candidate: CandidateFunction) -> str:
    return f"{candidate.path}\x1f{candidate.func_name}\x1f{candidate.lineno}"


def _load_candidates(store: EvidenceStore, project: str) -> list[CandidateFunction]:
    rows = store.conn.execute(
        """
        SELECT project, path, func_name, lineno, metrics_json, score
        FROM candidate_function
        WHERE project = ?
        ORDER BY score DESC, path ASC, func_name ASC, lineno ASC
        """,
        (project,),
    ).fetchall()
    result: list[CandidateFunction] = []
    for row in rows:
        try:
            metrics = json.loads(row["metrics_json"])
            result.append(
                CandidateFunction(
                    project=row["project"],
                    path=row["path"],
                    func_name=row["func_name"],
                    lineno=int(row["lineno"]),
                    cyclomatic=int(metrics["cyclomatic"]),
                    max_depth=int(metrics["max_depth"]),
                    has_type_hints=bool(metrics["has_type_hints"]),
                    pattern_hits=tuple(str(item) for item in metrics["pattern_hits"]),
                    executed_at_runtime=bool(metrics["executed_at_runtime"]),
                    score=float(row["score"]),
                )
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HuntError(
                f"candidate_function 行无法还原为 CandidateFunction："
                f"{row['path']}:{row['lineno']} {row['func_name']}"
            ) from exc
    return result


def _checkpoint_payload(
    run_id: str,
    project: str,
    processed: dict[str, bool],
    outcomes: list[HuntOutcome],
) -> dict[str, Any]:
    return {
        "schema": _CHECKPOINT_SCHEMA,
        "run_id": run_id,
        "project": project,
        "processed": sorted(processed),
        "outcomes": [asdict(item) for item in outcomes],
    }


def _write_checkpoint(
    path: Path,
    run_id: str,
    project: str,
    processed: dict[str, bool],
    outcomes: list[HuntOutcome],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _checkpoint_payload(run_id, project, processed, outcomes)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _load_checkpoint(path: Path, run_id: str, project: str) -> tuple[set[str], list[HuntOutcome]]:
    if not path.exists():
        return set(), []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema") != _CHECKPOINT_SCHEMA:
            raise HuntError(f"不支持的检查点 schema：{payload.get('schema')!r}")
        if payload.get("run_id") != run_id or payload.get("project") != project:
            raise HuntError("检查点的 run_id/project 与本次调用不一致")
        processed = {str(item) for item in payload["processed"]}
        outcomes = [HuntOutcome(**item) for item in payload["outcomes"]]
        return processed, outcomes
    except HuntError:
        raise
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise HuntError(f"检查点损坏，无法断点续跑：{path}（{exc}）") from exc


def _relative_parts(raw_path: str) -> tuple[str, ...]:
    normalized = raw_path.replace("\\", "/")
    path = PurePosixPath(normalized)
    if not normalized or path.is_absolute() or not path.parts or ".." in path.parts:
        raise HuntError(f"候选路径必须是仓库内相对路径：{raw_path!r}")
    return path.parts


def _finding_key_from_script(
    project: str,
    func_name: str,
    contract_src: str,
    script: str,
) -> str:
    """从已保存的四行复现脚本重建跨 run_id 稳定的 finding 摘要。"""
    lines = script.splitlines()
    reproduction = "raw:" + hashlib.sha256(script.encode("utf-8")).hexdigest()
    if len(lines) in {4, 5} and lines[0].startswith(_MODULE_HASH_PREFIX):
        module_hash = lines[0][len(_MODULE_HASH_PREFIX):].strip()
        matched = _EVAL_LINE.match(lines[-1])
        if re.fullmatch(r"[0-9a-f]{64}", module_hash) and matched is not None:
            try:
                invocation = ast.literal_eval(matched.group("literal"))
            except (SyntaxError, ValueError):
                invocation = None
            if isinstance(invocation, str):
                reproduction = hashlib.sha256(
                    f"{module_hash}\x1f{invocation}".encode("utf-8")
                ).hexdigest()
    payload = "\x1f".join((project, func_name, contract_src, reproduction)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _persisted_finding_keys(store: EvidenceStore, project: str) -> set[str]:
    return {
        _finding_key_from_script(
            project,
            finding.func_name,
            finding.contract_src,
            finding.counterexample,
        )
        for finding in store.findings()
        if finding.project == project
    }


def _outcome(
    candidate: CandidateFunction,
    status: HuntStatus,
    *,
    detail: str = "",
    verdict: Verdict | None = None,
    confidence: Confidence | None = None,
    fingerprint: str | None = None,
    finding_id: int | None = None,
) -> HuntOutcome:
    return HuntOutcome(
        path=candidate.path,
        func_name=candidate.func_name,
        lineno=candidate.lineno,
        score=candidate.score,
        status=status,
        detail=detail,
        verdict=verdict,
        confidence=confidence,
        fingerprint=fingerprint,
        finding_id=finding_id,
    )


Runner = Callable[..., ExecutionResult]
Minimizer = Callable[..., MinimalRepro]


def _evaluate_candidate(
    candidate: CandidateFunction,
    *,
    repo_root: Path,
    output_root: Path,
    project: str,
    run_id: str,
    store: EvidenceStore,
    existing_keys: set[str],
    timeout_seconds: float,
    per_condition_timeout: float | None,
    minimization_timeout_seconds: float,
    runner: Runner,
    minimizer: Minimizer,
) -> list[HuntOutcome]:
    try:
        parts = _relative_parts(candidate.path)
        source_path = repo_root.joinpath(*parts).resolve()
        if not source_path.is_relative_to(repo_root) or not source_path.is_file():
            raise HuntError(f"候选源文件不在仓库内或不存在：{candidate.path}")
        source = source_path.read_text(encoding="utf-8")
    except (HuntError, OSError, UnicodeError) as exc:
        return [_outcome(candidate, "source_error", detail=str(exc))]

    try:
        blocks = extract_function_contracts(
            source,
            func_name=candidate.func_name,
            lineno=candidate.lineno,
        )
    except SyntaxError as exc:
        return [_outcome(candidate, "source_error", detail=f"源码解析失败：{exc}")]
    if not blocks:
        return [_outcome(candidate, "no_contracts", detail="该函数没有可自动生成的候选契约")]

    # 每个候选使用独立目录，避免同一文件的下一个候选覆盖上一个 finding 的
    # 可执行复现所引用的注入副本。
    candidate_token = (
        f"L{candidate.lineno:05d}-"
        + hashlib.sha256(candidate.func_name.encode("utf-8")).hexdigest()[:8]
    )
    candidate_root = output_root / _project_key(project) / "candidates" / candidate_token
    source_context: PackageContext | None = package_context(source_path)
    run_cwd = repo_root
    run_env: dict[str, str] | None = None
    if source_context is not None:
        try:
            import_relative = source_context.import_root.relative_to(repo_root)
        except ValueError:
            return [_outcome(candidate, "source_error", detail="包导入根不在候选仓库内")]
        staged_import_root = candidate_root / import_relative
        staged_package = staged_import_root / source_context.top_package
        try:
            shutil.copytree(
                source_context.import_root / source_context.top_package,
                staged_package,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
        except OSError as exc:
            return [_outcome(candidate, "source_error", detail=f"包副本准备失败：{exc}")]
        destination = staged_import_root / source_path.relative_to(source_context.import_root)
    else:
        destination = candidate_root / Path(*parts)
    try:
        instrumented = write_instrumented_copy(source_path, destination, blocks)
    except (ContractInjectionError, OSError) as exc:
        return [_outcome(candidate, "source_error", detail=f"契约注入失败：{exc}")]

    instrumented_context = package_context(instrumented)
    if instrumented_context is not None:
        run_target: str | Path = instrumented_context.module_name
        run_cwd = instrumented_context.import_root
        inherited = os.environ.get("PYTHONPATH", "")
        run_env = {
            "PYTHONPATH": str(run_cwd)
            + (os.pathsep + inherited if inherited else "")
        }
    else:
        run_target = instrumented.resolve()
    runner_options: dict[str, Any] = {"cwd": run_cwd}
    if run_env is not None:
        runner_options["env"] = run_env
    try:
        result = runner(
            run_target,
            timeout_seconds=timeout_seconds,
            per_condition_timeout=per_condition_timeout,
            **runner_options,
        )
    except Exception as exc:
        # 单个候选的 runner 实现异常不能中断整轮；检查点仍会记录该候选，
        # 已保存的 finding 与其他候选不受影响。KeyboardInterrupt/SystemExit 不吞。
        return [
            _outcome(
                candidate,
                "execution_error",
                detail=f"crosshair runner 未预期异常：{type(exc).__name__}: {exc}",
            )
        ]
    if result.status == "execution_error":
        return [
            _outcome(
                candidate,
                "execution_error",
                detail=f"crosshair 执行失败：{result.stderr[-300:]}",
            )
        ]
    if result.status == "no_counterexample":
        return [_outcome(candidate, "no_counterexample", detail="本次预算内未发现反例")]

    contracts = blocks[0].contracts
    try:
        decisions = decide_verdict(
            result,
            contracts,
            project=project,
            function_source=source,
            function_name=candidate.func_name,
        )
    except VerdictError as exc:
        return [_outcome(candidate, "verdict_error", detail=str(exc))]

    if result.status in {"timeout", "tool_limitation"}:
        decision = decisions[0]
        return [
            _outcome(
                candidate,
                "tool_limitation",
                detail=decision.reason,
                verdict=decision.verdict,
                confidence=decision.confidence,
            )
        ]

    outcomes: list[HuntOutcome] = []
    for example, decision in zip(result.counterexamples, decisions):
        if decision.verdict == "duplicate":
            outcomes.append(
                _outcome(
                    candidate,
                    "duplicate",
                    detail=decision.reason,
                    verdict="duplicate",
                    confidence=decision.confidence,
                    fingerprint=decision.fingerprint,
                )
            )
            continue
        contract = decision.contract
        if contract is None:
            outcomes.append(
                _outcome(candidate, "verdict_error", detail="反例判定缺少归因契约")
            )
            continue
        try:
            repro = minimizer(
                example,
                workdir=run_cwd,
                timeout_seconds=minimization_timeout_seconds,
            )
        except (MinimizationError, OSError) as exc:
            outcomes.append(
                _outcome(
                    candidate,
                    "minimization_error",
                    detail=str(exc),
                    verdict=decision.verdict,
                    confidence=decision.confidence,
                    fingerprint=decision.fingerprint,
                )
            )
            continue
        except Exception as exc:
            # minimizer 自身的程序错误同样收敛为候选级 execution_error，
            # 不伪装成代码缺陷或最小化不可复现。
            outcomes.append(
                _outcome(
                    candidate,
                    "execution_error",
                    detail=f"反例最小化器未预期异常：{type(exc).__name__}: {exc}",
                )
            )
            continue

        contract_src = contract.render_decorator(DEFAULT_ALIAS)
        storage_key = _finding_key_from_script(
            project,
            candidate.func_name,
            contract_src,
            repro.script,
        )
        if storage_key in existing_keys:
            outcomes.append(
                _outcome(
                    candidate,
                    "duplicate",
                    detail="数据库中已有相同函数、契约与最小复现的 finding",
                    verdict="duplicate",
                    confidence="high",
                    fingerprint=storage_key,
                )
            )
            continue

        finding = Finding(
            run_id=run_id,
            project=project,
            func_name=candidate.func_name,
            contract_src=contract_src,
            counterexample=repro.script,
            verdict=decision.verdict,
            confidence=decision.confidence,
        )
        finding_id = store.add_finding(finding)
        existing_keys.add(storage_key)
        outcomes.append(
            _outcome(
                candidate,
                "saved",
                detail=decision.reason,
                verdict=decision.verdict,
                confidence=decision.confidence,
                fingerprint=storage_key,
                finding_id=finding_id,
            )
        )
    return outcomes


def hunt(
    store: EvidenceStore,
    project: str,
    repo_dir: str | os.PathLike[str],
    *,
    run_id: str | None = None,
    budget: int | None = None,
    output_root: str | os.PathLike[str] = "contracts_out",
    resume: bool = True,
    timeout_seconds: float = 30.0,
    per_condition_timeout: float | None = None,
    minimization_timeout_seconds: float = 5.0,
    runner: Runner = run_crosshair,
    minimizer: Minimizer = minimize_counterexample,
) -> HuntResult:
    """按 M2 候选分数运行完整的 M3 检测流水线。

    ``budget`` 是本次最多处理的候选函数数量；``None`` 表示处理全部未完成候选。
    ``resume=True`` 时从 ``contracts_out/<project>/hunt-<run_id>.json`` 继续，
    已处理候选不会重复消耗预算。不同 ``run_id`` 仍通过数据库已有 finding
    的去重摘要避免重复入库。``runner`` / ``minimizer`` 可注入 fake 以便离线
    单测；生产默认使用真实 crosshair 与隔离子进程最小化。
    """
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project 不能为空")
    budget_value = _validate_budget(budget)
    resolved_run_id = run_id or _default_run_id()
    if not resolved_run_id.strip():
        raise ValueError("run_id 不能为空")
    repo_root = Path(repo_dir).resolve()
    if not repo_root.is_dir():
        raise HuntError(f"repo_dir 不存在：{repo_root}")
    output = Path(output_root)
    checkpoint = _checkpoint_path(output, project, resolved_run_id)
    processed: set[str] = set()
    outcomes: list[HuntOutcome] = []
    loaded_from_checkpoint = False
    if resume:
        if checkpoint.exists():
            loaded_from_checkpoint = True
            processed, outcomes = _load_checkpoint(checkpoint, resolved_run_id, project)

    candidates = _load_candidates(store, project)
    existing_keys = _persisted_finding_keys(store, project)
    run_exists = store.conn.execute(
        "SELECT 1 FROM analysis_run WHERE run_id = ?", (resolved_run_id,)
    ).fetchone()
    if run_exists is None:
        store.start_run(
            resolved_run_id,
            tool_versions=_tool_versions(),
            notes=f"M3 contracts hunt: {project}",
        )

    evaluated_now = 0
    try:
        for candidate in candidates:
            key = _candidate_key(candidate)
            if key in processed:
                continue
            if budget_value is not None and evaluated_now >= budget_value:
                break
            evaluated_now += 1
            candidate_outcomes = _evaluate_candidate(
                candidate,
                repo_root=repo_root,
                output_root=output,
                project=project,
                run_id=resolved_run_id,
                store=store,
                existing_keys=existing_keys,
                timeout_seconds=timeout_seconds,
                per_condition_timeout=per_condition_timeout,
                minimization_timeout_seconds=minimization_timeout_seconds,
                runner=runner,
                minimizer=minimizer,
            )
            outcomes.extend(candidate_outcomes)
            processed.add(key)
            _write_checkpoint(
                checkpoint,
                resolved_run_id,
                project,
                {item: True for item in processed},
                outcomes,
            )
        if evaluated_now == 0 and not loaded_from_checkpoint:
            _write_checkpoint(
                checkpoint,
                resolved_run_id,
                project,
                {item: True for item in processed},
                outcomes,
            )
    finally:
        store.finish_run(resolved_run_id)

    skipped_from_checkpoint = sum(
        1 for candidate in candidates if _candidate_key(candidate) in processed
    ) - evaluated_now
    return HuntResult(
        run_id=resolved_run_id,
        project=project,
        candidates_total=len(candidates),
        evaluated_now=evaluated_now,
        skipped_from_checkpoint=skipped_from_checkpoint,
        outcomes=tuple(outcomes),
        checkpoint_path=checkpoint,
    )
