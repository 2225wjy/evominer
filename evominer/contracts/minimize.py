"""反例最小化：从 crosshair 诊断提取调用并删除无关参数（M3 任务 4）。

crosshair 已经通过符号求解把输入缩到较小范围，本模块在其基础上做第二步：

1. 从 ``when calling <调用>`` 中提取括号配对的 Python 调用；
2. 在一个隔离的子进程里真实执行注入后的模块，记录原始调用的结果；
3. 依次尝试去掉可省略的尾随位置参数与关键字参数，只保留仍产生**同一种**
   失败的调用；
4. 生成不超过 10 行的可执行复现脚本；包内模块额外把包导入根加入 ``sys.path``
   并以完整模块名导入，普通顶层模块仍保持四行脚本。

比较失败时使用“返回值的类型与 repr”或“异常的完整限定类型名”，不比较异常
消息全文，避免随机地址、路径等无关文本妨碍最小化。候选调用若因缺少必填参数
而产生 ``TypeError``，会在真正调用函数前由 ``inspect.signature.bind`` 拦截，
不会误当成原始 ``TypeError`` 复现。
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .package import PackageContext, package_context
from .runner import Counterexample

__all__ = [
    "MinimizationError",
    "ParsedInvocation",
    "MinimalRepro",
    "extract_invocation",
    "minimize_counterexample",
]

_CALL_MARKER = "when calling "
_SENTINEL = "__EVOMINER_REPRO__"


class MinimizationError(ValueError):
    """无法解析反例调用、原始反例不可复现或验证子进程异常时抛出。"""


@dataclass(frozen=True)
class ParsedInvocation:
    """从 crosshair 消息中解析出的结构化调用。"""

    function: str
    args: tuple[str, ...]
    keywords: tuple[tuple[str, str], ...]
    expression: str


@dataclass(frozen=True)
class MinimalRepro:
    """最小化结果及可审计的删参记录。"""

    source_path: Path
    original_invocation: str
    invocation: str
    removed_arguments: tuple[str, ...]
    oracle_calls: int
    module_sha256: str
    module_name: str | None = None
    import_root: Path | None = None

    @property
    def lines(self) -> tuple[str, ...]:
        """可执行复现脚本：普通模块四行，包模块五行，均不超过 10 行。"""
        if self.module_name is not None and self.import_root is not None:
            return (
                f"# evominer-module-sha256: {self.module_sha256}",
                "import importlib, sys",
                f"sys.path.insert(0, {str(self.import_root)!r})",
                f"_namespace = vars(importlib.import_module({self.module_name!r}))",
                f"eval({self.invocation!r}, _namespace)",
            )
        return (
            f"# evominer-module-sha256: {self.module_sha256}",
            "import runpy",
            f"_namespace = runpy.run_path({str(self.source_path)!r})",
            f"eval({self.invocation!r}, _namespace)",
        )

    @property
    def script(self) -> str:
        return "\n".join(self.lines) + "\n"

    @property
    def line_count(self) -> int:
        return len(self.lines)


def _balanced_call(text: str, start: int) -> str:
    """从函数名起始处截到第一个平衡的右括号，正确跳过字符串内的括号。"""
    depth = 0
    quote: str | None = None
    escaped = False
    seen_open = False
    for index in range(start, len(text)):
        char = text[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
            seen_open = True
        elif char == ")" and seen_open:
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise MinimizationError("crosshair 消息中的调用括号不平衡")


def _parse_call_node(expression: str) -> ast.Call:
    try:
        parsed = ast.parse(expression, mode="eval").body
    except SyntaxError as exc:
        raise MinimizationError(f"反例调用不是合法 Python 表达式：{expression!r}") from exc
    if not isinstance(parsed, ast.Call):
        raise MinimizationError(f"反例不是函数调用：{expression!r}")
    if any(isinstance(arg, ast.Starred) for arg in parsed.args):
        raise MinimizationError("暂不支持最小化含 *args 展开的调用")
    if any(keyword.arg is None for keyword in parsed.keywords):
        raise MinimizationError("暂不支持最小化含 **kwargs 展开的调用")
    return parsed


def _render_call(node: ast.Call) -> str:
    return ast.unparse(node)


def extract_invocation(message: str) -> ParsedInvocation:
    """从 ``... when calling f(args) (which returns ...)`` 提取调用。

    只接受普通函数/属性调用；lambda、动态表达式、``*args`` 与 ``**kwargs``
    展开无法可靠地按参数逐个删除，会明确抛 :class:`MinimizationError`。
    """
    marker_at = message.find(_CALL_MARKER)
    if marker_at < 0:
        raise MinimizationError("crosshair 消息不含 'when calling' 调用信息")
    rest = message[marker_at + len(_CALL_MARKER):].lstrip()
    matched = re.match(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*\s*\(", rest, re.UNICODE)
    if matched is None:
        raise MinimizationError(f"无法识别被调用函数：{rest!r}")
    paren_at = matched.end() - 1
    raw_call = rest[:paren_at] + _balanced_call(rest, paren_at)
    node = _parse_call_node(raw_call)
    canonical = _render_call(node)
    return ParsedInvocation(
        function=ast.unparse(node.func),
        args=tuple(ast.unparse(arg) for arg in node.args),
        keywords=tuple((kw.arg or "", ast.unparse(kw.value)) for kw in node.keywords),
        expression=canonical,
    )


#: 独立验证子进程。标准输入是调用 JSON，输出最后一个哨兵行是执行结果。
#: 该脚本不把用户代码 import 进主分析进程，并为每次候选创建全新状态。
_WORKER_SOURCE = r"""
import importlib
import inspect
import json
import runpy
import sys

payload = json.loads(sys.stdin.read())
sentinel = "__EVOMINER_REPRO__"
result_stream = sys.stdout

def emit(value):
    result_stream.write(sentinel + json.dumps(value, ensure_ascii=True) + "\n")
    result_stream.flush()

def type_name(value_type):
    return value_type.__module__ + "." + value_type.__qualname__

path = payload["module_path"]
module_name = payload.get("module_name")
try:
    if module_name:
        import_root = payload["import_root"]
        if import_root not in sys.path:
            sys.path.insert(0, import_root)
        namespace = vars(importlib.import_module(module_name))
    else:
        if path not in sys.path:
            sys.path.insert(0, str(__import__("pathlib").Path(path).resolve().parent))
        namespace = runpy.run_path(path, run_name="<evominer_repro_target>")
except BaseException as exc:
    emit({"ok": False, "kind": "load_error", "type": type_name(type(exc)), "message": str(exc)})
    raise SystemExit(0)

try:
    target = eval(payload["function"], namespace)
    args = [eval(item, namespace) for item in payload["args"]]
    kwargs = {name: eval(item, namespace) for name, item in payload["keywords"]}
except BaseException as exc:
    emit({"ok": False, "kind": "argument_eval_error", "type": type_name(type(exc))})
    raise SystemExit(0)

try:
    signature = inspect.signature(target)
except (TypeError, ValueError):
    signature = None
if signature is not None:
    try:
        signature.bind(*args, **kwargs)
    except TypeError as exc:
        emit({"ok": False, "kind": "invalid_call", "type": type_name(type(exc)), "message": str(exc)})
        raise SystemExit(0)

try:
    returned = target(*args, **kwargs)
except BaseException as exc:
    emit({"ok": True, "kind": "raise", "type": type_name(type(exc)), "message": str(exc)[:500]})
else:
    try:
        representation = repr(returned)
    except BaseException:
        representation = "<unrepresentable>"
    emit({"ok": True, "kind": "return", "type": type_name(type(returned)), "repr": representation})
"""


def _observe_call(
    module_path: Path,
    call: ast.Call,
    *,
    python_executable: str | os.PathLike[str],
    timeout_seconds: float,
    cwd: Path | None,
    context: PackageContext | None = None,
) -> dict[str, Any]:
    """在独立子进程观察一次调用的返回/异常，返回可比较的 outcome。"""
    if context is None:
        context = package_context(module_path)
    payload = {
        "module_path": str(module_path),
        "module_name": context.module_name if context is not None else None,
        "import_root": str(context.import_root) if context is not None else None,
        "function": ast.unparse(call.func),
        "args": [ast.unparse(item) for item in call.args],
        "keywords": [(item.arg, ast.unparse(item.value)) for item in call.keywords],
    }
    env = os.environ.copy()
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    try:
        completed = subprocess.run(
            [os.fspath(python_executable), "-c", _WORKER_SOURCE],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            cwd=os.fspath(cwd) if cwd is not None else None,
            env=env,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MinimizationError(f"验证候选调用超时（{timeout_seconds:g} 秒）：{_render_call(call)}") from exc
    except OSError as exc:
        raise MinimizationError(f"无法启动反例验证子进程：{exc}") from exc

    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(_SENTINEL):
            try:
                outcome = json.loads(line[len(_SENTINEL):])
            except json.JSONDecodeError as exc:
                raise MinimizationError("反例验证子进程返回了损坏的 JSON") from exc
            if not isinstance(outcome, dict) or "ok" not in outcome:
                raise MinimizationError("反例验证子进程返回结构不合法")
            return outcome
    detail = (completed.stderr or completed.stdout).strip()[-500:]
    raise MinimizationError(f"反例验证子进程没有返回结果：{detail or '无诊断输出'}")


def _outcome_key(outcome: Mapping[str, Any]) -> tuple[Any, ...]:
    if not outcome.get("ok"):
        return ("invalid", outcome.get("kind"), outcome.get("type"))
    if outcome.get("kind") == "raise":
        return ("raise", outcome.get("type"))
    return ("return", outcome.get("type"), outcome.get("repr"))


def _validate_timeout(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 < float(value) < float("inf")):
        raise ValueError(f"timeout_seconds 必须是有限正数，收到 {value!r}")
    return float(value)


def minimize_counterexample(
    counterexample: Counterexample,
    *,
    workdir: str | os.PathLike[str] | None = None,
    python_executable: str | os.PathLike[str] | None = None,
    timeout_seconds: float = 5.0,
) -> MinimalRepro:
    """删除无关参数并返回带模块摘要的可执行复现（普通四行、包模块五行）。

    ``workdir`` 用于解析 crosshair 输出中的相对文件名，默认当前目录。原始
    调用必须能在注入模块上复现同一失败，否则抛 ``MinimizationError``。
    每次尝试都在新子进程运行并受 ``timeout_seconds`` 限制。
    """
    timeout = _validate_timeout(timeout_seconds)
    parsed = extract_invocation(counterexample.message)
    raw_path = Path(counterexample.filename)
    base = Path(workdir) if workdir is not None else Path.cwd()
    module_path = (raw_path if raw_path.is_absolute() else base / raw_path).resolve()
    if not module_path.is_file():
        raise MinimizationError(f"找不到反例对应的注入模块：{module_path}")
    module_sha256 = hashlib.sha256(module_path.read_bytes()).hexdigest()
    context = package_context(module_path)
    call = _parse_call_node(parsed.expression)
    executable = python_executable if python_executable is not None else sys.executable
    cwd = base if base.exists() and base.is_dir() else module_path.parent

    def observe(candidate: ast.Call) -> dict[str, Any]:
        return _observe_call(
            module_path,
            candidate,
            python_executable=executable,
            timeout_seconds=timeout,
            cwd=cwd,
            context=context,
        )

    baseline = observe(call)
    calls = 1
    if baseline.get("kind") in {"load_error", "argument_eval_error"}:
        raise MinimizationError(
            f"原始反例无法在注入模块上求值：{baseline.get('type', '未知错误')} {baseline.get('message', '')}"
        )
    if not baseline.get("ok"):
        raise MinimizationError(f"原始反例不是合法调用：{baseline.get('message', '')}")
    if baseline.get("kind") != "raise":
        raise MinimizationError(
            "原始反例在注入模块上正常返回，未复现契约违例或异常；请确认反例与模块版本匹配"
        )
    wanted = _outcome_key(baseline)
    removed: list[str] = []

    # 先删关键字参数，再删尾随位置参数；每次成功都从头重试，直至不动点。
    while True:
        accepted = False
        for index in range(len(call.keywords) - 1, -1, -1):
            original = call.keywords[index]
            trial = copy.deepcopy(call)
            del trial.keywords[index]
            calls += 1
            if _outcome_key(observe(trial)) == wanted:
                removed.append(f"{original.arg}={ast.unparse(original.value)}")
                call = trial
                accepted = True
                break
        if accepted:
            continue

        for index in range(len(call.args) - 1, -1, -1):
            original_arg = call.args[index]
            trial = copy.deepcopy(call)
            del trial.args[index]
            calls += 1
            if _outcome_key(observe(trial)) == wanted:
                removed.append(f"位置参数[{index}]={ast.unparse(original_arg)}")
                call = trial
                accepted = True
                break
        if not accepted:
            break

    invocation = _render_call(call)
    return MinimalRepro(
        source_path=module_path,
        original_invocation=parsed.expression,
        invocation=invocation,
        removed_arguments=tuple(removed),
        oracle_calls=calls,
        module_sha256=module_sha256,
        module_name=context.module_name if context is not None else None,
        import_root=context.import_root if context is not None else None,
    )
