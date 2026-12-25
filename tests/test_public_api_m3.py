"""M3 契约注入公共接口的错误契约与输入形态测试。

`test_contracts_injector.py` 覆盖了正常注入路径；这里补公共入口的异常契约
（语法错误、传入非法元素）和惰性 Iterable 输入，以及失败时不得留下半成品文件。
"""

import pytest

from evominer.contracts import (
    ContractInjectionError,
    extract_function_contracts,
    inject_source,
    write_instrumented_copy,
)


def test_extract_function_contracts_rejects_syntax_error_via_ast():
    with pytest.raises(SyntaxError):
        extract_function_contracts("def broken(:\n    pass\n")


def test_inject_source_rejects_invalid_python_with_contract_error():
    with pytest.raises(ContractInjectionError):
        inject_source("def broken(:\n", ())


def test_inject_source_accepts_single_pass_iterable_and_noop_without_targets():
    source = "def f(x: int) -> int:\n    return x\n"
    blocks = extract_function_contracts(source)
    assert inject_source(source, (block for block in blocks)) == inject_source(source, blocks)
    assert inject_source(source, blocks) != source
    assert inject_source(source, iter(())) == source


def test_non_function_contracts_element_is_rejected_with_type_error():
    source = "def f(x: int) -> int:\n    return x\n"
    with pytest.raises(TypeError):
        inject_source(source, [("f", 1, ())])


def test_write_copy_with_bad_syntax_raises_and_leaves_no_partial_output(tmp_path):
    src = tmp_path / "bad.py"
    src.write_text("def broken(:\n", encoding="utf-8")
    dest = tmp_path / "contracts_out" / "bad.py"
    with pytest.raises(ContractInjectionError):
        write_instrumented_copy(src, dest, ())
    assert not dest.exists(), "解析失败时不能留下写了一半的副本"
