"""libcst 注入器测试：位置、顺序、幂等性与“只写副本”保证。"""

from pathlib import Path
import runpy

import icontract
import pytest

from evominer.contracts.injector import (
    ContractInjectionError,
    inject_source,
    write_instrumented_copy,
)
from evominer.contracts.templates import (
    ContractCandidate,
    FunctionContracts,
    extract_function_contracts,
)


def _sample_source() -> str:
    return (
        '"""模块说明。"""\n'
        "from __future__ import annotations\n"
        "\n"
        "import os\n"
        "\n"
        "def positive(x: int) -> int:\n"
        "    assert x > 0\n"
        "    return x\n"
    )


def test_inject_source_adds_import_after_docstring_and_future_then_decorates():
    source = _sample_source()
    before = source
    output = inject_source(source, extract_function_contracts(source))
    assert source == before

    doc = output.index('"""模块说明。"""')
    future = output.index("from __future__ import annotations")
    marker = output.index("import icontract as _evominer_icontract")
    stdlib = output.index("import os")
    assert doc < future < marker < stdlib
    assert (
        "@_evominer_icontract.require(lambda x: isinstance(x, int))\n"
        "@_evominer_icontract.ensure(lambda result: isinstance(result, int))\n"
        "@_evominer_icontract.require(lambda x: x > 0)\n"
        "def positive"
    ) in output
    assert output.count("import icontract as _evominer_icontract") == 1
    compile(output, "<instrumented>", "exec")


def test_instrumented_source_runs_and_icontract_reports_pre_and_post_violations(tmp_path: Path):
    source = (
        "def positive(x: int) -> int:\n"
        "    assert x > 0\n"
        "    return x\n"
        "\n"
        "def typed(x: int) -> int:\n"
        "    return x\n"
        "\n"
        "def wrong_return(x: int) -> str:\n"
        "    return x\n"
    )
    output = inject_source(source, extract_function_contracts(source))
    # icontract 生成违例说明时会用 inspect 读回磁盘上的 lambda 源码，因此写入临时文件再加载。
    instrumented = tmp_path / "instrumented.py"
    instrumented.write_text(output, encoding="utf-8")
    namespace = runpy.run_path(str(instrumented))
    positive = namespace["positive"]
    typed = namespace["typed"]
    wrong_return = namespace["wrong_return"]

    assert positive(2) == 2
    assert typed(2) == 2
    with pytest.raises(icontract.ViolationError):
        positive(0)
    with pytest.raises(icontract.ViolationError):
        typed("2")
    with pytest.raises(icontract.ViolationError):
        wrong_return(2)


def test_injection_is_idempotent_for_source():
    source = _sample_source()
    blocks = extract_function_contracts(source)
    once = inject_source(source, blocks)
    # 行号随新增装饰器下移；流水线重跑时会从副本重新提取契约与位置。
    twice = inject_source(once, extract_function_contracts(once))
    assert twice == once
    assert once.count("import icontract as _evominer_icontract") == 1
    assert once.count("@_evominer_icontract.require(lambda x: x > 0)") == 1


def test_custom_alias_can_reuse_existing_icontract_import():
    source = "import icontract as law\n\ndef f(x: int):\n    return x\n"
    output = inject_source(source, extract_function_contracts(source), alias="law")
    assert "@law.require(lambda x: isinstance(x, int))" in output
    assert output.count("import icontract") == 1


def test_alias_bound_to_another_module_is_rejected():
    source = _sample_source().replace("import os", "import os as _evominer_icontract")
    with pytest.raises(ContractInjectionError, match="绑定"):
        inject_source(source, extract_function_contracts(_sample_source()))


def test_invalid_alias_is_rejected():
    with pytest.raises(ContractInjectionError, match="别名"):
        inject_source(_sample_source(), extract_function_contracts(_sample_source()), alias="bad-name")


def test_existing_decorators_stay_outermost():
    source = (
        "class C:\n"
        "    # 保留原注释\n"
        "    @staticmethod\n"
        "    def f(x: int) -> int:\n"
        "        return x\n"
    )
    output = inject_source(source, extract_function_contracts(source))
    assert "    # 保留原注释\n" in output
    assert (
        "    @staticmethod\n"
        "    @_evominer_icontract.require(lambda x: isinstance(x, int))\n"
        "    @_evominer_icontract.ensure(lambda result: isinstance(result, int))\n"
        "    def f"
    ) in output


def test_same_name_functions_are_disambiguated_by_line_number():
    source = (
        "def outer(x: int):\n"
        "    def inner(y: str):\n"
        "        return y\n"
        "    return inner(str(x))\n"
        "\n"
        "def inner(z: float):\n"
        "    return z\n"
    )
    target = extract_function_contracts(source, func_name="inner", lineno=6)
    output = inject_source(source, target)
    assert output.count("@_evominer_icontract") == 1
    assert "lambda y" not in output
    assert (
        "@_evominer_icontract.require(lambda z: isinstance(z, float))\n"
        "def inner(z: float):"
    ) in output


def test_missing_target_raises_before_any_output_is_written(tmp_path: Path):
    source_path = tmp_path / "repo" / "mod.py"
    destination = tmp_path / "contracts_out" / "mod.py"
    source_path.parent.mkdir(parents=True)
    source_path.write_text("def f(x: int):\n    return x\n", encoding="utf-8")
    missing = FunctionContracts(
        "not_there",
        1,
        (
            ContractCandidate(
                "require",
                "lambda x: x > 0",
                "docstring",
                "low",
                "x must be positive",
            ),
        ),
    )
    with pytest.raises(ContractInjectionError, match="not_there@1"):
        write_instrumented_copy(source_path, destination, (missing,))
    assert not destination.exists()


def test_write_copy_never_overwrites_source_and_preserves_original_bytes(tmp_path: Path):
    source_path = tmp_path / "repo" / "pkg" / "mod.py"
    destination = tmp_path / "contracts_out" / "pkg" / "mod.py"
    source_path.parent.mkdir(parents=True)
    source = _sample_source()
    source_path.write_bytes(source.encode("utf-8"))
    blocks = extract_function_contracts(source)

    returned = write_instrumented_copy(source_path, destination, blocks)
    assert returned == destination
    assert source_path.read_bytes() == source.encode("utf-8")
    copied = destination.read_text(encoding="utf-8")
    assert "@_evominer_icontract.require(lambda x: x > 0)" in copied

    with pytest.raises(ContractInjectionError, match="相同"):
        write_instrumented_copy(source_path, source_path, blocks)
    assert source_path.read_bytes() == source.encode("utf-8")


def test_write_copy_is_idempotent(tmp_path: Path):
    source_path = tmp_path / "repo.py"
    destination = tmp_path / "contracts_out" / "repo.py"
    source = "def f(x: int):\n    return x\n"
    source_path.write_text(source, encoding="utf-8")
    blocks = extract_function_contracts(source)
    write_instrumented_copy(source_path, destination, blocks)
    first = destination.read_bytes()
    write_instrumented_copy(source_path, destination, blocks)
    assert destination.read_bytes() == first
    assert first.decode("utf-8").count("import icontract") == 1


def test_no_targets_leaves_source_untouched():
    source = "# 注释与空行都保留\n\nprint('hi')\n"
    assert inject_source(source, ()) == source


def test_invalid_target_metadata_is_rejected():
    source = "def f(x):\n    return x\n"
    bad = FunctionContracts("bad-name", 1, ())
    with pytest.raises(ContractInjectionError, match="函数名"):
        inject_source(source, (bad,))
    bad_line = FunctionContracts("f", 0, ())
    with pytest.raises(ContractInjectionError, match="行号"):
        inject_source(source, (bad_line,))
