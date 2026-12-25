"""契约模板库测试：注解、入口断言与 docstring 的分级提取。"""

import pytest

from evominer.contracts.templates import (
    ContractCandidate,
    extract_function_contracts,
)


def _contracts(source: str, name: str = "f"):
    found = [item for item in extract_function_contracts(source) if item.func_name == name]
    assert len(found) == 1
    return found[0].contracts


def _predicates(contracts, origin: str | None = None) -> list[str]:
    return [
        item.predicate
        for item in contracts
        if origin is None or item.origin == origin
    ]


def test_annotation_predicates_cover_builtins_optional_union_and_containers():
    source = (
        "from typing import Any, Optional\n"
        "def f(x: int, y: Optional[list[int]], flag: bool = False,\n"
        "      raw: Any = None, forward: 'Thing' = None,\n"
        "      *args: int, **kwargs: str) -> str | None:\n"
        "    pass\n"
    )
    contracts = _contracts(source)
    assert _predicates(contracts) == [
        "lambda x: isinstance(x, int)",
        "lambda y: (y is None or isinstance(y, list))",
        "lambda flag: isinstance(flag, bool)",
        "lambda result: (result is None or isinstance(result, str))",
    ]
    assert {item.kind for item in contracts if item.predicate.startswith("lambda result")} == {
        "ensure"
    }
    assert all(item.origin == "type_annotation" for item in contracts)
    assert all(item.confidence == "high" for item in contracts)
    assert [item.evidence for item in contracts] == [
        "x: int",
        "y: Optional[list[int]]",
        "flag: bool",
        "-> str | None",
    ]


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        ("int | str", "(isinstance(x, int) or isinstance(x, str))"),
        ("typing.Union[int, bytes]", "(isinstance(x, int) or isinstance(x, bytes))"),
        ("typing.Optional[str]", "(x is None or isinstance(x, str))"),
        ("typing.Annotated[int, 'meta']", "isinstance(x, int)"),
        ("dict[str, int]", "isinstance(x, dict)"),
        ("typing.Tuple[int, ...]", "isinstance(x, tuple)"),
        ("None", "x is None"),
        ("Any", None),
        ("typing.Sequence[int]", None),
        ("'ForwardRef'", None),
    ],
)
def test_annotation_translation_is_conservative(annotation, expected):
    source = f"def f(x: {annotation}):\n    pass\n"
    contracts = extract_function_contracts(source)
    actual = _predicates(contracts[0].contracts) if contracts else []
    assert actual == ([f"lambda x: {expected}"] if expected else [])


def test_method_receiver_is_not_a_precondition_but_other_params_are():
    source = (
        "class C:\n"
        "    def method(self: 'C', x: int) -> None:\n"
        "        return None\n"
        "    @classmethod\n"
        "    def make(cls: type, name: str):\n"
        "        return cls()\n"
    )
    method = _contracts(source, "method")
    assert _predicates(method) == [
        "lambda x: isinstance(x, int)",
        "lambda result: result is None",
    ]
    make = _contracts(source, "make")
    assert _predicates(make) == ["lambda name: isinstance(name, str)"]


def test_async_function_is_supported():
    contracts = _contracts("async def f(x: int) -> str:\n    return str(x)\n")
    assert _predicates(contracts) == [
        "lambda x: isinstance(x, int)",
        "lambda result: isinstance(result, str)",
    ]


def test_only_unconditional_leading_asserts_become_medium_confidence_contracts():
    source = (
        "def f(x, y: int):\n"
        '    """入口约束。"""\n'
        '    assert x > 0, "x 必须为正数"\n'
        "    assert isinstance(y, int) and x <= 100\n"
        "    z = x + y\n"
        "    assert z < 1000\n"
        "    return z\n"
    )
    contracts = _contracts(source)
    asserts = [item for item in contracts if item.origin == "assert"]
    assert _predicates(asserts) == [
        "lambda x: x > 0",
        "lambda x, y: isinstance(y, int) and x <= 100",
    ]
    assert all(item.kind == "require" for item in asserts)
    assert all(item.confidence == "medium" for item in asserts)
    assert asserts[0].evidence == "assert x > 0"
    assert all("< 1000" not in item.predicate for item in asserts)


@pytest.mark.parametrize(
    "assertion",
    [
        "assert obj.value > 0",
        "assert x.isascii()",
        "assert helper(x)",
        "assert x < LIMIT",
        "assert (x := 1)",
        "assert [i for i in range(x)]",
        "assert True",
    ],
)
def test_assert_with_side_effect_dependency_or_no_params_is_not_lifted(assertion):
    source = f"def f(x):\n    {assertion}\n    return x\n"
    assert extract_function_contracts(source) == ()


def test_varargs_assertion_is_not_lifted():
    source = "def f(x, *args):\n    assert x > 0 and len(args) > 0\n"
    # 断言整体引用 *args 时无法安全搬到函数入口，宁可不提升这一整条断言。
    assert extract_function_contracts(source) == ()


@pytest.mark.parametrize(
    ("description", "predicate"),
    [
        ("must be non-empty", "lambda x: len(x) > 0"),
        ("must be non-negative", "lambda x: x >= 0"),
        ("must be positive", "lambda x: x > 0"),
        ("must be negative", "lambda x: x < 0"),
        ("must not be None", "lambda x: x is not None"),
        ("should be an integer", "lambda x: isinstance(x, int)"),
        ("must be a string", "lambda x: isinstance(x, str)"),
        ("must be greater than -2", "lambda x: x > -2"),
        ("must be at least 3", "lambda x: x >= 3"),
        ("must be less than 10.5", "lambda x: x < 10.5"),
        ("must be at most 8", "lambda x: x <= 8"),
    ],
)
def test_docstring_rules_create_low_confidence_requirements(description, predicate):
    source = f'def f(x):\n    """x {description}."""\n    return x\n'
    contracts = _contracts(source)
    assert len(contracts) == 1
    candidate = contracts[0]
    assert isinstance(candidate, ContractCandidate)
    assert candidate.kind == "require"
    assert candidate.predicate == predicate
    assert candidate.origin == "docstring"
    assert candidate.confidence == "low"
    assert "[" in candidate.evidence and "]" in candidate.evidence


def test_docstring_supports_sphinx_google_and_multiple_sentences():
    source = (
        "def f(lower, upper, items, count):\n"
        '    """参数说明。\n\n'
        "    :param lower: must be non-negative.\n"
        "    upper: Must be at most 9.\n"
        "    items must be non-empty. count must be positive.\n"
        "    unrelated must be positive.\n"
        '    """\n'
        "    return count\n"
    )
    contracts = _contracts(source)
    assert _predicates(contracts) == [
        "lambda lower: lower >= 0",
        "lambda upper: upper <= 9",
        "lambda items: len(items) > 0",
        "lambda count: count > 0",
    ]
    assert all(item.origin == "docstring" and item.confidence == "low" for item in contracts)


def test_docstring_ignores_non_constraints_unknown_params_and_malformed_numbers():
    source = (
        "def f(x, y):\n"
        '    """x is important. y must be greater than 1e999999. '
        'x must feel good.\n'
        '    :param z: must be positive.\n'
        '    """\n'
        "    return x, y\n"
    )
    assert extract_function_contracts(source) == ()


def test_same_predicate_keeps_highest_confidence_source():
    source = (
        "def f(x: int):\n"
        '    """x must be an integer."""\n'
        "    assert isinstance(x, int)\n"
        "    return x\n"
    )
    contracts = _contracts(source)
    assert _predicates(contracts) == ["lambda x: isinstance(x, int)"]
    assert contracts[0].origin == "type_annotation"
    assert contracts[0].confidence == "high"


def test_filter_by_name_and_line_disambiguates_nested_functions():
    source = (
        "def outer(x: int):\n"
        "    def inner(y: str):\n"
        "        return y\n"
        "    return inner(str(x))\n"
        "def inner(z: float):\n"
        "    return z\n"
    )
    all_inner = [item for item in extract_function_contracts(source) if item.func_name == "inner"]
    assert [(item.func_name, item.lineno) for item in all_inner] == [("inner", 2), ("inner", 5)]
    chosen = extract_function_contracts(source, func_name="inner", lineno=5)
    assert len(chosen) == 1 and _predicates(chosen[0].contracts) == [
        "lambda z: isinstance(z, float)"
    ]
    assert extract_function_contracts(source, func_name="missing") == ()


def test_render_decorator_and_alias_validation():
    item = ContractCandidate(
        kind="require",
        predicate="lambda x: x > 0",
        origin="docstring",
        confidence="low",
        evidence="x must be positive",
    )
    assert item.render_decorator() == "@icontract.require(lambda x: x > 0)"
    assert item.render_decorator("ic") == "@ic.require(lambda x: x > 0)"
    with pytest.raises(ValueError):
        item.render_decorator("not-valid")
