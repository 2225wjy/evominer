"""crosshair 执行器测试：命令构造、输出解析、状态归类与超时隔离。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import evominer.contracts.runner as runner_module
from evominer.contracts import (
    Counterexample,
    ExecutionResult,
    build_crosshair_command,
    parse_counterexamples,
    run_crosshair,
)


def test_parse_documented_icontract_counterexample():
    stdout = "/tmp/xh_demo2.py:4: error: false when calling reciprocal(101) (which returns 0)\n"
    examples = parse_counterexamples(stdout)
    assert len(examples) == 1
    item = examples[0]
    assert isinstance(item, Counterexample)
    assert item.filename == "/tmp/xh_demo2.py"
    assert item.lineno == 4
    assert item.message == "false when calling reciprocal(101) (which returns 0)"
    assert item.called_function == "reciprocal"
    assert item.raw.startswith("/tmp/xh_demo2.py:4: error:")


def test_parse_multiple_examples_with_windows_paths_and_exception_messages():
    stdout = (
        r"C:\repo\pkg\calc.py:12: error: ValueError: 42 when calling pkg.calc.f(42)" + "\n"
        "progress: 50%\n"
        "mod.py:20: info: ok\n"
        "mod.py:21: error: AssertionError:  when calling g(0)\n"
    )
    examples = parse_counterexamples(stdout)
    assert [(e.filename, e.lineno, e.called_function) for e in examples] == [
        (r"C:\repo\pkg\calc.py", 12, "pkg.calc.f"),
        ("mod.py", 21, "g"),
    ]
    assert examples[0].message.startswith("ValueError: 42")


def test_parse_strips_ansi_color_codes():
    stdout = "\x1b[31mfoo.py:3: error:\x1b[0m false when calling foofn(0)\r\n"
    example = parse_counterexamples(stdout)[0]
    assert example.filename == "foo.py"
    assert example.message == "false when calling foofn(0)"
    assert "\x1b" not in example.raw


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("", ()),
        ("no parseable diagnostics\nWARNING: nothing\n", ()),
        ("foo.py:not-a-line: error: ignored\n", ()),
        ("foo.py:3: warning: ignored\n", ()),
    ],
)
def test_parse_ignores_non_counterexample_lines(stdout, expected):
    assert parse_counterexamples(stdout) == expected


def test_counterexample_without_call_phrase_has_no_function_name():
    item = Counterexample("x.py", 1, "Error while evaluating post condition", "raw")
    assert item.called_function is None


def test_execution_result_truthiness_helper():
    item = Counterexample("x.py", 1, "false when calling f()", "raw")
    assert ExecutionResult("counterexample", ("cmd",), 1, 0.1, counterexamples=(item,)).has_counterexample
    assert not ExecutionResult("no_counterexample", ("cmd",), 0, 0.1).has_counterexample


def test_default_command_uses_current_python_module_and_icontract_only():
    command = build_crosshair_command("contracts_out/mod.py")
    assert command == (
        sys.executable,
        "-m",
        "crosshair",
        "check",
        "--analysis_kind=icontract",
        "contracts_out/mod.py",
    )


def test_command_formats_limits_extra_args_and_pathlike(tmp_path: Path):
    target = tmp_path / "contracts_out" / "mod.py"
    executable = tmp_path / "venv" / "python.exe"
    command = build_crosshair_command(
        target,
        python_executable=executable,
        per_condition_timeout=1.5,
        per_path_timeout=0.25,
        max_uninteresting_iterations=0,
        analysis_kind=" icontract,PEP316 ",
        extra_args=("--report_verbose",),
    )
    assert command == (
        os.fspath(executable),
        "-m",
        "crosshair",
        "check",
        "--analysis_kind=icontract,PEP316",
        "--per_condition_timeout=1.5",
        "--per_path_timeout=0.25",
        "--max_uninteresting_iterations=0",
        "--report_verbose",
        os.fspath(target),
    )


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), float("-inf"), True, "3"])
def test_command_rejects_invalid_timeouts(bad):
    with pytest.raises(ValueError, match="有限正数"):
        build_crosshair_command("x.py", per_condition_timeout=bad)
    with pytest.raises(ValueError, match="有限正数"):
        build_crosshair_command("x.py", per_path_timeout=bad)


@pytest.mark.parametrize("bad", [-1, 1.5, True, "2"])
def test_command_rejects_invalid_iteration_limit(bad):
    with pytest.raises(ValueError, match="非负整数"):
        build_crosshair_command("x.py", max_uninteresting_iterations=bad)


def test_command_rejects_empty_target_kind_and_non_string_extra_arg():
    with pytest.raises(ValueError, match="目标"):
        build_crosshair_command("   ")
    with pytest.raises(ValueError, match="analysis_kind"):
        build_crosshair_command("x.py", analysis_kind=" ")
    with pytest.raises(TypeError, match="字符串"):
        build_crosshair_command("x.py", extra_args=(123,))  # type: ignore[arg-type]


def _install_fake_run(monkeypatch, completed, captured=None, clock=(10.0, 10.375)):
    ticks = iter(clock)
    monkeypatch.setattr(runner_module.time, "perf_counter", lambda: next(ticks))

    def fake_run(command, **kwargs):
        if captured is not None:
            captured["command"] = command
            captured.update(kwargs)
        return completed

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)


def test_run_passes_safe_subprocess_options_environment_and_parses_result(monkeypatch, tmp_path):
    completed = subprocess.CompletedProcess(
        ["ignored"],
        1,
        stdout="out.py:4: error: false when calling f(0)\n",
        stderr="diagnostic\n",
    )
    captured: dict[str, object] = {}
    _install_fake_run(monkeypatch, completed, captured)

    result = run_crosshair(
        "contracts_out/out.py",
        timeout_seconds=2.5,
        per_condition_timeout=1.5,
        max_uninteresting_iterations=3,
        python_executable="C:/custom/python.exe",
        cwd=tmp_path,
        env={"EVOMINER_TEST": "yes", "PYTHONUTF8": "0"},
        extra_args=("--report_verbose",),
    )

    assert result.status == "counterexample"
    assert result.returncode == 1
    assert result.duration_seconds == 0.375
    assert result.stdout.startswith("out.py:4")
    assert result.stderr == "diagnostic\n"
    assert [item.called_function for item in result.counterexamples] == ["f"]
    assert result.command == tuple(captured["command"])
    assert result.command[0] == "C:/custom/python.exe"
    assert "--per_condition_timeout=1.5" in result.command
    assert "--max_uninteresting_iterations=3" in result.command
    assert "--report_verbose" in result.command

    assert captured["shell"] is False
    assert captured["check"] is False
    assert captured["capture_output"] is True
    assert captured["text"] is True
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"
    assert captured["timeout"] == 2.5
    assert captured["cwd"] == os.fspath(tmp_path)
    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert child_env["PYTHONIOENCODING"] == "utf-8"
    assert child_env["PYTHONUTF8"] == "0", "调用方显式 env 应可覆盖默认值"
    assert child_env["EVOMINER_TEST"] == "yes"
    assert "PATH" in child_env or "Path" in child_env


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "status", "count"),
    [
        (0, "", "", "no_counterexample", 0),
        (0, "progress only\n", "", "no_counterexample", 0),
        (1, "f.py:1: error: false when calling f(0)\n", "", "counterexample", 1),
        (
            1,
            "f.py:2: error: A when calling f(1)\nf.py:9: error: B when calling f(2)\n",
            "",
            "counterexample",
            2,
        ),
        (
            0,
            "",
            "WARNING: Targets found, but contain no checkable functions.\n",
            "tool_limitation",
            0,
        ),
        (2, "", "CrosshairUnsupported: unsupported construct\n", "tool_limitation", 0),
        (2, "", "This syntax is not supported by the tracer\n", "tool_limitation", 0),
        (1, "", "Cannot determine signature of \"x.f\"\n", "tool_limitation", 0),
        (0, "", "No functions or methods found.\n", "tool_limitation", 0),
        (1, "", "Traceback: ImportError: No module named 'missing'\n", "execution_error", 0),
        (2, "", 'File not found: "missing.py"\n', "execution_error", 0),
        (-9, "", "killed\n", "execution_error", 0),
    ],
)
def test_run_classifies_exit_codes_outputs_and_limitations(
    monkeypatch, returncode, stdout, stderr, status, count
):
    completed = subprocess.CompletedProcess(["cmd"], returncode, stdout=stdout, stderr=stderr)
    _install_fake_run(monkeypatch, completed)
    result = run_crosshair("x.py")
    assert result.status == status
    assert result.returncode == returncode
    assert len(result.counterexamples) == count
    assert result.stdout == stdout
    assert result.stderr == stderr


def test_wall_timeout_kills_subprocess_contract_and_keeps_partial_output(monkeypatch):
    ticks = iter([100.0, 102.3456])
    monkeypatch.setattr(runner_module.time, "perf_counter", lambda: next(ticks))
    seen: dict[str, object] = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(
            command,
            kwargs["timeout"],
            output="partial.py:3: error: false when calling f(9)\n",
            stderr=b"still working",
        )

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    result = run_crosshair("partial.py", timeout_seconds=3.25)

    assert seen["timeout"] == 3.25
    assert result.status == "timeout"
    assert result.returncode is None
    assert result.duration_seconds == 2.346
    assert result.stderr == "still working"
    assert result.counterexamples[0].called_function == "f"
    assert result.command[-1] == "partial.py"


def test_launch_oserror_becomes_execution_error_instead_of_crashing(monkeypatch):
    ticks = iter([20.0, 20.125])
    monkeypatch.setattr(runner_module.time, "perf_counter", lambda: next(ticks))

    def fake_run(command, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", command[0])

    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    result = run_crosshair("x.py", python_executable="/missing/python")

    assert result.status == "execution_error"
    assert result.returncode is None
    assert result.duration_seconds == 0.125
    assert result.stdout == ""
    assert "FileNotFoundError" in result.stderr
    assert result.command[0] == "/missing/python"


@pytest.mark.parametrize("bad", [0, -0.1, float("nan"), float("inf"), True])
def test_run_rejects_invalid_wall_timeout_before_spawning(monkeypatch, bad):
    def should_not_run(*args, **kwargs):
        raise AssertionError("参数非法时不应启动子进程")

    monkeypatch.setattr(runner_module.subprocess, "run", should_not_run)
    with pytest.raises(ValueError, match="timeout_seconds"):
        run_crosshair("x.py", timeout_seconds=bad)


def test_real_crosshair_reports_known_icontract_bug(tmp_path: Path):
    """真实求解冒烟；在原生 DLL 被本机策略拦截的环境中跳过并给出明确原因。"""
    pytest.importorskip("icontract")
    target = tmp_path / "reciprocal_demo.py"
    target.write_text(
        "from icontract import ensure, require\n\n"
        "@require(lambda x: x > 0)\n"
        "@ensure(lambda result: result > 0)\n"
        "def reciprocal(x: int) -> int:\n"
        "    return 100 // x\n",
        encoding="utf-8",
    )
    result = run_crosshair(
        target,
        timeout_seconds=45.0,
        per_condition_timeout=8.0,
        cwd=tmp_path,
    )
    diagnostics = (result.stderr + "\n" + result.stdout).lower()
    unavailable_markers = (
        "dll load failed",
        "libz3.dll",
        "no module named crosshair",
        "no module named z3",
    )
    if result.status == "execution_error" and any(
        marker in diagnostics for marker in unavailable_markers
    ):
        pytest.skip("本机无法加载 crosshair/z3 原生扩展；真实求解由 Linux CI 覆盖")

    assert result.status == "counterexample", (
        result.status,
        result.returncode,
        result.stdout,
        result.stderr,
    )
    assert result.returncode == 1
    assert any(item.called_function == "reciprocal" for item in result.counterexamples)
