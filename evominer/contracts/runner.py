"""用 `crosshair check` 执行注入后的契约，并标准化运行结果（M3 任务 3）。

本模块只依赖标准库，不在进程内 import crosshair。求解器放在独立子进程里，
这样原生扩展崩溃、死循环或超时不会拖垮主分析进程；调用方在单元测试里也可以
替换 ``subprocess.run``，不需要真的安装 z3。

状态口径：

- ``no_counterexample``：退出码 0 且未发现可识别的能力限制告警；
- ``counterexample``：stdout 至少有一条 ``文件:行号: error: 消息``；
- ``timeout``：超过调用方设定的墙钟预算，由本模块终止子进程；
- ``tool_limitation``：crosshair 明确报告没有可检查目标、签名无法确定或不支持；
- ``execution_error``：命令无法启动、导入用户代码失败或其他非预期退出。

注意：crosshair 对静默跳过的路径可能仍返回 0，因此 ``no_counterexample``
只能表示“本次预算内没有找到反例”，不能证明函数在所有输入上正确。
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

CrosshairStatus = Literal[
    "no_counterexample",
    "counterexample",
    "timeout",
    "tool_limitation",
    "execution_error",
]

__all__ = [
    "CrosshairStatus",
    "Counterexample",
    "ExecutionResult",
    "build_crosshair_command",
    "parse_counterexamples",
    "run_crosshair",
]

#: crosshair 机器可读错误行；文件名使用 .+ 以兼容 Windows 盘符中的冒号。
_ERROR_LINE: re.Pattern[str] = re.compile(
    r"^(?P<filename>.+?):(?P<lineno>\d+): error: (?P<message>.*)$"
)
_ANSI_ESCAPE: re.Pattern[str] = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CALLED_FUNCTION: re.Pattern[str] = re.compile(
    r"\bwhen calling\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\("
)

#: 只在没有反例时用于区分“工具明确说做不了”与执行器/导入失败。
_TOOL_LIMITATION: re.Pattern[str] = re.compile(
    r"Targets found, but contain no checkable functions"
    r"|\bCrosshairUnsupported\b"
    r"|\bunsupported\s+(?:syntax|construct|constructs|node|operation|feature|type)\b"
    r"|\b(?:is|are)\s+not\s+supported\b"
    r"|Cannot determine signature"
    r"|No functions or methods found",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Counterexample:
    """crosshair 输出的一行反例诊断。"""

    filename: str
    lineno: int
    message: str
    raw: str

    @property
    def called_function(self) -> str | None:
        """从 ``when calling f(...)`` 中提取被调用函数名；无法判断时返回 None。"""
        matched = _CALLED_FUNCTION.search(self.message)
        return matched.group(1) if matched else None


@dataclass(frozen=True)
class ExecutionResult:
    """一次 crosshair 子进程运行的不可变快照。"""

    status: CrosshairStatus
    command: tuple[str, ...]
    returncode: int | None
    duration_seconds: float
    stdout: str = ""
    stderr: str = ""
    counterexamples: tuple[Counterexample, ...] = ()

    @property
    def has_counterexample(self) -> bool:
        return bool(self.counterexamples)


def parse_counterexamples(stdout: str) -> tuple[Counterexample, ...]:
    """解析 stdout 中的反例行，忽略进度、info 与其他非诊断文本。

    先去除 ANSI 颜色码，以兼容人为在终端开启彩色输出的场景。行号必须能
    转为整数才会被识别，避免把普通日志误判为反例。
    """
    result: list[Counterexample] = []
    for original in stdout.splitlines():
        line = _ANSI_ESCAPE.sub("", original).strip()
        matched = _ERROR_LINE.match(line)
        if matched is None:
            continue
        result.append(
            Counterexample(
                filename=matched.group("filename"),
                lineno=int(matched.group("lineno")),
                message=matched.group("message").strip(),
                raw=line,
            )
        )
    return tuple(result)


def _positive_finite(name: str, value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise ValueError(f"{name} 必须是有限正数，收到 {value!r}")
    return float(value)


def build_crosshair_command(
    target: str | os.PathLike[str],
    *,
    python_executable: str | os.PathLike[str] | None = None,
    per_condition_timeout: float | None = None,
    per_path_timeout: float | None = None,
    max_uninteresting_iterations: int | None = None,
    analysis_kind: str = "icontract",
    extra_args: Sequence[str] = (),
) -> tuple[str, ...]:
    """构造等价的 ``python -m crosshair check`` 命令（不经过 shell）。

    默认只分析 ``icontract`` 契约，避免把源码中保留的原 assert 再当成
    PEP 316 契约重复检查。可用 ``extra_args`` 追加 crosshair 原生命令行选项。
    """
    target_text = os.fspath(target)
    if not target_text.strip():
        raise ValueError("crosshair 目标不能为空")
    if not isinstance(analysis_kind, str) or not analysis_kind.strip():
        raise ValueError("analysis_kind 必须是非空字符串")
    if max_uninteresting_iterations is not None:
        if (
            isinstance(max_uninteresting_iterations, bool)
            or not isinstance(max_uninteresting_iterations, int)
            or max_uninteresting_iterations < 0
        ):
            raise ValueError("max_uninteresting_iterations 必须是非负整数")

    executable = os.fspath(python_executable) if python_executable is not None else sys.executable
    command = [executable, "-m", "crosshair", "check", f"--analysis_kind={analysis_kind.strip()}"]
    if per_condition_timeout is not None:
        seconds = _positive_finite("per_condition_timeout", per_condition_timeout)
        command.append(f"--per_condition_timeout={seconds:g}")
    if per_path_timeout is not None:
        seconds = _positive_finite("per_path_timeout", per_path_timeout)
        command.append(f"--per_path_timeout={seconds:g}")
    if max_uninteresting_iterations is not None:
        command.append(f"--max_uninteresting_iterations={max_uninteresting_iterations}")
    for argument in extra_args:
        if not isinstance(argument, str):
            raise TypeError("extra_args 的每个元素都必须是字符串")
        command.append(argument)
    command.append(target_text)
    return tuple(command)


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _classify(
    returncode: int,
    stdout: str,
    stderr: str,
) -> tuple[CrosshairStatus, tuple[Counterexample, ...]]:
    examples = parse_counterexamples(stdout)
    if examples:
        return "counterexample", examples
    diagnostic = _ANSI_ESCAPE.sub("", stderr)
    if _TOOL_LIMITATION.search(diagnostic):
        return "tool_limitation", ()
    if returncode == 0:
        return "no_counterexample", ()
    return "execution_error", ()


def run_crosshair(
    target: str | os.PathLike[str],
    *,
    timeout_seconds: float = 30.0,
    per_condition_timeout: float | None = None,
    per_path_timeout: float | None = None,
    max_uninteresting_iterations: int | None = None,
    analysis_kind: str = "icontract",
    extra_args: Sequence[str] = (),
    python_executable: str | os.PathLike[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> ExecutionResult:
    """在独立子进程运行 crosshair 并返回标准化结果。

    ``timeout_seconds`` 是主进程控制的墙钟上限；``per_condition_timeout`` /
    ``per_path_timeout`` 是 crosshair 自己的 CPU 时间预算。发生墙钟超时会终止
    子进程并返回 ``status='timeout'``，不会抛出 ``TimeoutExpired``。

    子进程默认设置 ``PYTHONDONTWRITEBYTECODE=1``，避免在被分析的副本旁写
    ``__pycache__``；可通过 ``env`` 追加或覆盖环境变量。子进程无法启动、
    Python 解释器不存在等情况统一返回 ``execution_error``。
    """
    timeout = _positive_finite("timeout_seconds", timeout_seconds)
    command = build_crosshair_command(
        target,
        python_executable=python_executable,
        per_condition_timeout=per_condition_timeout,
        per_path_timeout=per_path_timeout,
        max_uninteresting_iterations=max_uninteresting_iterations,
        analysis_kind=analysis_kind,
        extra_args=extra_args,
    )
    child_env = os.environ.copy()
    child_env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
    )
    if env is not None:
        child_env.update({str(key): str(value) for key, value in env.items()})

    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=os.fspath(cwd) if cwd is not None else None,
            env=child_env,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = round(time.perf_counter() - started, 3)
        stdout = _text(exc.stdout)
        return ExecutionResult(
            status="timeout",
            command=command,
            returncode=None,
            duration_seconds=elapsed,
            stdout=stdout,
            stderr=_text(exc.stderr),
            counterexamples=parse_counterexamples(stdout),
        )
    except OSError as exc:
        elapsed = round(time.perf_counter() - started, 3)
        return ExecutionResult(
            status="execution_error",
            command=command,
            returncode=None,
            duration_seconds=elapsed,
            stderr=f"{type(exc).__name__}: {exc}",
        )

    elapsed = round(time.perf_counter() - started, 3)
    stdout = _text(completed.stdout)
    stderr = _text(completed.stderr)
    status, examples = _classify(completed.returncode, stdout, stderr)
    return ExecutionResult(
        status=status,
        command=command,
        returncode=completed.returncode,
        duration_seconds=elapsed,
        stdout=stdout,
        stderr=stderr,
        counterexamples=examples,
    )
