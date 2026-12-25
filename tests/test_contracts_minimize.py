"""反例最小化测试：调用提取、真实子进程删参与可执行复现脚本。"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import icontract
import pytest

from evominer.contracts import (
    Counterexample,
    MinimalRepro,
    MinimizationError,
    extract_invocation,
    minimize_counterexample,
)


def _example(message: str, filename: str = "injected.py") -> Counterexample:
    return Counterexample(filename, 4, message, f"{filename}:4: error: {message}")


def test_extract_documented_crosshair_invocation():
    parsed = extract_invocation("false when calling reciprocal(101) (which returns 0)")
    assert parsed.function == "reciprocal"
    assert parsed.args == ("101",)
    assert parsed.keywords == ()
    assert parsed.expression == "reciprocal(101)"


def test_extract_nested_call_respects_quotes_brackets_and_keywords():
    message = (
        "ValueError: 42 when calling pkg.mod.f('a)(b', [1, (2, 3)], "
        "flag=True, data={'x': ')'}) (which returns 1)"
    )
    parsed = extract_invocation(message)
    assert parsed.function == "pkg.mod.f"
    assert parsed.args == ("'a)(b'", "[1, (2, 3)]")
    assert parsed.keywords == (("flag", "True"), ("data", "{'x': ')'}"))
    # 输出必须能被重新解析，且丢弃 trailing (which returns ...)
    reparsed = extract_invocation(f"false when calling {parsed.expression} (which returns 1)")
    assert reparsed == parsed


def test_extract_escaped_quote_and_empty_call():
    parsed = extract_invocation(r"false when calling f('it\'s ) fine') (which returns None)")
    assert ast.literal_eval(parsed.args[0]) == "it's ) fine"
    empty = extract_invocation("false when calling f() (which returns False)")
    assert (empty.function, empty.args, empty.keywords, empty.expression) == ("f", (), (), "f()")


@pytest.mark.parametrize(
    ("message", "fragment"),
    [
        ("ValueError: 42 without invocation", "when calling"),
        ("false when calling <lambda>(1)", "无法识别"),
        ("false when calling f(1, 2", "括号不平衡"),
        ("false when calling f(1,,2)", "调用不是合法"),
        ("false when calling f(*args)", "\\*args"),
        ("false when calling f(**kwargs)", "\\*\\*kwargs"),
    ],
)
def test_extract_rejects_unparseable_or_unsupported_invocations(message, fragment):
    with pytest.raises(MinimizationError, match=fragment):
        extract_invocation(message)


@pytest.fixture
def injected_module(tmp_path: Path) -> Path:
    target = tmp_path / "injected.py"
    target.write_text(
        "from icontract import ensure\n\n"
        "@ensure(lambda values, scale, strict, limit: len(values) > 0)\n"
        "def normalize(values, scale=2, strict=False, limit=10):\n"
        "    return len(values) * scale if not strict or limit > 0 else -1\n\n"
        "@ensure(lambda result: result > 100)\n"
        "def keyword_case(a, b=1, c=2):\n"
        "    return a + b + c\n\n"
        "@ensure(lambda result: result == 0)\n"
        "def marker_matters(items, marker=0):\n"
        "    return marker\n\n"
        "def plain(value, extra=1):\n"
        "    return value + extra\n",
        encoding="utf-8",
    )
    return target


def test_minimize_removes_trailing_positional_args_and_builds_executable_script(
    injected_module: Path, tmp_path: Path
):
    example = _example(
        "false when calling normalize([], 2, False, 10) (which returns 0)",
        str(injected_module),
    )
    result = minimize_counterexample(example, workdir=tmp_path, timeout_seconds=10)
    assert isinstance(result, MinimalRepro)
    assert result.source_path == injected_module.resolve()
    assert result.original_invocation == "normalize([], 2, False, 10)"
    assert result.invocation == "normalize([])"
    assert result.removed_arguments == (
        "位置参数[3]=10",
        "位置参数[2]=False",
        "位置参数[1]=2",
    )
    assert result.oracle_calls == 5, "1 次基准 + 3 次成功删参 + 1 次必填参数保留"
    assert result.module_sha256 == hashlib.sha256(injected_module.read_bytes()).hexdigest()
    assert result.line_count == 4 <= 10
    assert result.script.startswith(f"# evominer-module-sha256: {result.module_sha256}\n")
    assert result.script.endswith("\n")
    assert "runpy.run_path" in result.script
    with pytest.raises(icontract.ViolationError):
        exec(compile(result.script, "<minimal-repro>", "exec"), {})


def test_minimize_removes_irrelevant_keyword_args(injected_module: Path, tmp_path: Path):
    example = _example(
        "false when calling keyword_case(0, b=1, c=2) (which returns 3)",
        str(injected_module),
    )
    result = minimize_counterexample(example, workdir=tmp_path, timeout_seconds=10)
    assert result.invocation == "keyword_case(0)"
    assert result.removed_arguments == ("c=2", "b=1")
    assert result.oracle_calls == 4, "删完关键字后还会确认必填位置参数 0 不可删除"

    namespace: dict[str, object] = {}
    with pytest.raises(icontract.ViolationError):
        exec(compile(result.script, "<minimal-repro>", "exec"), namespace)


def test_minimize_keeps_argument_that_changes_outcome(injected_module: Path, tmp_path: Path):
    example = _example(
        "false when calling marker_matters([1], marker=5) (which returns 5)",
        str(injected_module),
    )
    result = minimize_counterexample(example, workdir=tmp_path, timeout_seconds=10)
    # 去掉 marker 后返回默认 0，后置条件不再违例，因此必须保留它。
    assert result.invocation == "marker_matters([1], marker=5)"
    assert result.removed_arguments == ()
    assert result.oracle_calls == 3, "基线与两个被拒绝的删参候选各执行一次"


def test_relative_filename_uses_workdir(injected_module: Path, tmp_path: Path):
    example = _example(
        "false when calling keyword_case(0, b=1, c=2)",
        injected_module.name,
    )
    result = minimize_counterexample(example, workdir=tmp_path, timeout_seconds=10)
    assert result.source_path == injected_module.resolve()
    assert result.invocation == "keyword_case(0)"


def test_stale_counterexample_that_returns_normally_is_rejected(
    injected_module: Path, tmp_path: Path
):
    example = _example(
        "false when calling plain(1, extra=2) (which returns 3)",
        str(injected_module),
    )
    with pytest.raises(MinimizationError, match="正常返回"):
        minimize_counterexample(example, workdir=tmp_path, timeout_seconds=10)


def test_missing_module_and_invalid_timeout_are_reported(tmp_path: Path):
    example = _example("false when calling f(1)", str(tmp_path / "missing.py"))
    with pytest.raises(MinimizationError, match="找不到"):
        minimize_counterexample(example, workdir=tmp_path)
    with pytest.raises(ValueError, match="有限正数"):
        minimize_counterexample(example, timeout_seconds=0)
    with pytest.raises(ValueError, match="有限正数"):
        minimize_counterexample(example, timeout_seconds=float("inf"))


def test_unlaunchable_python_becomes_minimization_error(injected_module: Path, tmp_path: Path):
    example = _example(
        "false when calling keyword_case(0, b=1, c=2)",
        str(injected_module),
    )
    with pytest.raises(MinimizationError, match="无法启动"):
        minimize_counterexample(
            example,
            workdir=tmp_path,
            python_executable=tmp_path / "missing-python.exe",
        )


def test_slow_candidate_is_stopped_by_subprocess_timeout(tmp_path: Path):
    target = tmp_path / "slow.py"
    target.write_text(
        "import time\nfrom icontract import ensure\n"
        "@ensure(lambda result: result > 0)\n"
        "def slow(value=1):\n    time.sleep(5)\n    return 0\n",
        encoding="utf-8",
    )
    example = _example("false when calling slow() (which returns 0)", str(target))
    with pytest.raises(MinimizationError, match="超时"):
        minimize_counterexample(example, workdir=tmp_path, timeout_seconds=0.05)
