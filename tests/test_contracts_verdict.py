"""verdict 判定测试：来源分层、错误契约、工具限制、真 bug 与去重。"""

from __future__ import annotations

import pytest

from evominer.contracts import (
    ContractCandidate,
    Counterexample,
    ExecutionResult,
    FunctionSemantics,
    VerdictDecision,
    VerdictError,
    analyze_function_semantics,
    decide_verdict,
    finding_fingerprint,
)


def _contract(
    origin: str,
    kind: str = "require",
    predicate: str = "lambda x: x > 0",
    confidence: str | None = None,
) -> ContractCandidate:
    levels = {"type_annotation": "high", "assert": "medium", "docstring": "low"}
    return ContractCandidate(
        kind=kind,  # type: ignore[arg-type]
        predicate=predicate,
        origin=origin,  # type: ignore[arg-type]
        confidence=confidence or levels[origin],  # type: ignore[arg-type]
        evidence=f"{origin} evidence",
    )


def _result(
    status: str = "counterexample",
    *messages: str,
    stderr: str = "",
) -> ExecutionResult:
    examples = tuple(
        Counterexample("injected.py", index + 1, message, f"injected.py:{index + 1}: error: {message}")
        for index, message in enumerate(messages)
    )
    return ExecutionResult(
        status=status,  # type: ignore[arg-type]
        command=("python", "-m", "crosshair", "check", "injected.py"),
        returncode=1 if status == "counterexample" else 0,
        duration_seconds=0.1,
        stdout="\n".join(item.raw for item in examples),
        stderr=stderr,
        counterexamples=examples,
    )


def test_fingerprint_normalizes_call_whitespace_and_depends_on_root_evidence():
    first = Counterexample("a.py", 1, "false when calling f(1, 0) (which returns 0)", "raw")
    spaced = Counterexample("b.py", 99, "false when calling f( 1, 0 ) (which returns 9)", "raw")
    other_value = Counterexample("a.py", 1, "false when calling f(2, 0) (which returns 0)", "raw")
    contract_a = _contract("type_annotation", predicate="lambda a, b: a > b")
    contract_b = _contract("docstring", predicate="lambda a, b: a != b")

    base = finding_fingerprint("proj/a", first, contract_a)
    assert base == finding_fingerprint("proj/a", spaced, contract_a)
    assert base != finding_fingerprint("proj/a", other_value, contract_a)
    assert base != finding_fingerprint("proj/a", first, contract_b)
    assert base != finding_fingerprint("proj/b", first, contract_a)
    assert len(base) == 20 and all(char in "0123456789abcdef" for char in base)


def test_fingerprint_falls_back_for_unparseable_invocation():
    first = Counterexample("a.py", 1, "false when calling <lambda>(1)", "raw")
    spaced = Counterexample("b.py", 2, "false when calling   <lambda>(1) ", "raw")
    other = Counterexample("c.py", 3, "ValueError: boom", "raw")
    assert finding_fingerprint("p", first) == finding_fingerprint("p", spaced)
    assert finding_fingerprint("p", first) != finding_fingerprint("p", other)


def test_no_counterexample_produces_no_finding():
    assert decide_verdict(_result("no_counterexample"), []) == ()


@pytest.mark.parametrize(
    ("status", "fragment"),
    [("timeout", "墙钟预算"), ("tool_limitation", "构造不受支持")],
)
def test_timeout_and_capability_limit_are_high_confidence_tool_limitations(status, fragment):
    [decision] = decide_verdict(_result(status, stderr="diagnostic"), [])
    assert isinstance(decision, VerdictDecision)
    assert (decision.verdict, decision.confidence) == ("tool_limitation", "high")
    assert fragment in decision.reason
    assert decision.fingerprint is None and decision.contract is None


def test_execution_error_and_inconsistent_result_are_rejected():
    with pytest.raises(VerdictError, match="执行环境异常"):
        decide_verdict(_result("execution_error", stderr="DLL load failed"), [])
    with pytest.raises(VerdictError, match="缺少可解析"):
        decide_verdict(_result("counterexample"), [_contract("assert")])


def test_missing_contracts_cannot_form_verdict():
    with pytest.raises(VerdictError, match="缺少候选契约"):
        decide_verdict(_result("counterexample", "false when calling f(1)"), [])


@pytest.mark.parametrize(
    ("contract", "message", "verdict", "confidence"),
    [
        # 显式后置类型声明被违反：真 bug 的中置信度证据，允许人工复核类型是否滞后。
        (
            _contract("type_annotation", "ensure", "lambda result: isinstance(result, int)", "high"),
            "false when calling f(1) (which returns 'x')",
            "real_bug",
            "medium",
        ),
        # 同一后置谓词若来自自然语言猜测，只能先判契约写错。
        (
            _contract("docstring", "ensure", "lambda result: result > 0", "low"),
            "false when calling f(1) (which returns 0)",
            "bad_contract",
            "high",
        ),
        # 显式可执行后置断言强于类型提示。
        (
            _contract("assert", "ensure", "lambda result: result > 0", "medium"),
            "AssertionError:  when calling f(1)",
            "real_bug",
            "high",
        ),
        # 前置契约若真的拒绝了反例，应先审查契约是否过强。
        (
            _contract("type_annotation"),
            "Precondition violated: x > 0 when calling f(-1)",
            "bad_contract",
            "medium",
        ),
        (
            _contract("assert"),
            "pre-condition failed when calling f(-1)",
            "bad_contract",
            "medium",
        ),
        (
            _contract("docstring"),
            "precondition violated when calling f(-1)",
            "bad_contract",
            "high",
        ),
        # 只有 allow-false 风格才把 require 的 false 结果视为前置契约问题。
        (
            _contract("type_annotation"),
            "false when calling f(-1) (which returns False)",
            "bad_contract",
            "medium",
        ),
        # crosshair 报告函数体异常；前置条件作为输入假设已满足。
        (
            _contract("type_annotation"),
            "ValueError: bad input when calling f(1)",
            "real_bug",
            "medium",
        ),
        (
            _contract("assert"),
            "RuntimeError: broken when calling f(1)",
            "real_bug",
            "medium",
        ),
        (
            _contract("assert"),
            "AssertionError:  when calling f(1)",
            "real_bug",
            "high",
        ),
        # 低置信度 docstring 命中反例时保守归为错契约，不直接上报真 bug。
        (
            _contract("docstring"),
            "ValueError: bad input when calling f(1)",
            "bad_contract",
            "medium",
        ),
    ],
)
def test_judgement_matrix(contract, message, verdict, confidence):
    [decision] = decide_verdict(_result("counterexample", message), [contract], project="demo")
    assert (decision.verdict, decision.confidence) == (verdict, confidence)
    assert decision.contract == contract
    assert decision.reason
    assert decision.fingerprint and len(decision.fingerprint) == 20


def test_contract_predicate_itself_crashing_is_bad_contract_regardless_of_origin():
    contract = _contract("type_annotation", "ensure", "lambda result: result.missing", "high")
    message = "Error while evaluating post condition: AttributeError when calling f(1)"
    [decision] = decide_verdict(_result("counterexample", message), [contract])
    assert (decision.verdict, decision.confidence) == ("bad_contract", "high")
    assert "自身报错" in decision.reason


def test_postcondition_is_preferred_over_stronger_precondition_for_attribution():
    pre = _contract("type_annotation", "require", "lambda x: isinstance(x, int)", "high")
    post = _contract("docstring", "ensure", "lambda result: result > 0", "low")
    message = "false when calling f(1) (which returns 0)"
    [decision] = decide_verdict(_result("counterexample", message), [pre, post])
    assert decision.contract == post
    assert decision.verdict == "bad_contract"


def test_existing_fingerprint_marks_duplicate_before_semantic_judgement():
    contract = _contract("type_annotation", "ensure", "lambda result: isinstance(result, int)", "high")
    example = Counterexample(
        "injected.py", 3, "false when calling f(1) (which returns 'x')", "raw"
    )
    fingerprint = finding_fingerprint("demo", example, contract)
    [duplicate] = decide_verdict(
        _result("counterexample", example.message),
        [contract],
        project="demo",
        existing_fingerprints=(fingerprint,),
    )
    assert (duplicate.verdict, duplicate.confidence) == ("duplicate", "high")
    assert duplicate.fingerprint == fingerprint
    assert "已出现过" in duplicate.reason


def test_duplicates_within_same_batch_are_folded_after_first_finding():
    contract = _contract("type_annotation", "ensure", "lambda result: isinstance(result, int)", "high")
    result = _result(
        "counterexample",
        "false when calling f(1) (which returns 'x')",
        "false when calling f( 1 ) (which returns 'y')",
    )
    first, second = decide_verdict(result, [contract], project="demo")
    assert first.verdict == "real_bug"
    assert second.verdict == "duplicate"
    assert second.fingerprint == first.fingerprint


def test_same_call_in_another_project_is_not_duplicate():
    contract = _contract("type_annotation", "ensure", "lambda result: isinstance(result, int)", "high")
    example = Counterexample("x.py", 1, "false when calling f(1) (which returns 'x')", "raw")
    fingerprint = finding_fingerprint("project-a", example, contract)
    [decision] = decide_verdict(
        _result("counterexample", example.message),
        [contract],
        project="project-b",
        existing_fingerprints=[fingerprint],
    )
    assert decision.verdict == "real_bug"


def test_function_semantics_collects_only_own_explicit_raises_and_private_flag():
    source = (
        "import requests\n"
        "def check_header(value):\n"
        "    if value == '':\n"
        "        raise ValueError('empty')\n"
        "    if value == 'bad':\n"
        "        raise requests.exceptions.InvalidHeader('bad')\n"
        "    def nested():\n"
        "        raise TypeError('nested is a separate function')\n"
        "    class Local:\n"
        "        def method(self):\n"
        "            raise LookupError('class is a separate scope')\n"
        "    return None\n"
        "def _private_helper():\n"
        "    raise KeyError('private')\n"
    )
    semantics = analyze_function_semantics(source, "check_header")
    assert isinstance(semantics, FunctionSemantics)
    assert semantics.explicit_raise_types == frozenset({"ValueError", "InvalidHeader"})
    assert semantics.is_private is False
    private = analyze_function_semantics(source, "_private_helper")
    assert private.explicit_raise_types == frozenset({"KeyError"})
    assert private.is_private is True
    assert analyze_function_semantics("def broken(:", "x").explicit_raise_types == frozenset()
    assert analyze_function_semantics(None, "_only_name").is_private is True


def test_explicit_validation_raise_is_bad_contract_not_real_bug():
    source = (
        "class InvalidHeader(Exception):\n"
        "    pass\n"
        "def check_header_validity(value) -> None:\n"
        "    if not value:\n"
        "        raise InvalidHeader('invalid')\n"
        "    return None\n"
    )
    contract = _contract(
        "type_annotation", "ensure", "lambda result: result is None", "high"
    )
    message = "InvalidHeader: invalid when calling check_header_validity('')"
    [decision] = decide_verdict(
        _result("counterexample", message),
        [contract],
        function_source=source,
        function_name="check_header_validity",
    )
    assert (decision.verdict, decision.confidence) == ("bad_contract", "high")
    assert "显式 raise InvalidHeader" in decision.reason
    assert "校验/错误语义" in decision.reason


def test_unrelated_exception_type_is_not_masked_by_other_explicit_raises():
    source = (
        "def f(value) -> None:\n"
        "    if value == 0:\n"
        "        raise ValueError('validation')\n"
        "    return None\n"
    )
    contract = _contract(
        "type_annotation", "ensure", "lambda result: result is None", "high"
    )
    [decision] = decide_verdict(
        _result(
            "counterexample",
            "TypeError: unrelated failure when calling f(object())",
        ),
        [contract],
        function_source=source,
        function_name="f",
    )
    assert (decision.verdict, decision.confidence) == ("real_bug", "medium")


@pytest.mark.parametrize("payload", ["'\\x00'", "'\\u0000'", "'" + "\x00" + "'"])
def test_nul_control_character_counterexample_is_bad_contract(payload):
    contract = _contract(
        "type_annotation", "ensure", "lambda result: isinstance(result, str)", "high"
    )
    message = f"ValueError: invalid when calling f({payload})"
    [decision] = decide_verdict(_result("counterexample", message), [contract], function_name="f")
    assert (decision.verdict, decision.confidence) == ("bad_contract", "high")
    assert "NUL 控制字符" in decision.reason
    assert "前置契约" in decision.reason


def test_private_helper_is_conservatively_bad_contract_without_source():
    contract = _contract(
        "type_annotation", "ensure", "lambda result: isinstance(result, int)", "high"
    )
    message = "ValueError: invalid when calling _internal_helper(1)"
    [decision] = decide_verdict(_result("counterexample", message), [contract])
    assert (decision.verdict, decision.confidence) == ("bad_contract", "medium")
    assert "私有辅助函数" in decision.reason


def test_explicit_raise_has_higher_precedence_than_private_helper():
    source = (
        "def _internal_helper(value):\n"
        "    raise ValueError('validation')\n"
    )
    contract = _contract("type_annotation", "ensure", "lambda result: result is None", "high")
    [decision] = decide_verdict(
        _result("counterexample", "ValueError: validation when calling _internal_helper(1)"),
        [contract],
        function_source=source,
        function_name="_internal_helper",
    )
    assert (decision.verdict, decision.confidence) == ("bad_contract", "high")
    assert "显式 raise ValueError" in decision.reason
