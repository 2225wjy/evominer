import ast

from qwerty.structure.metrics import analyze_function, analyze_module


def _one(source: str):
    tree = ast.parse(source)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    return analyze_function(fn)


def test_trivial_function_is_complexity_one_and_flat():
    m = _one("def f(x):\n    return x\n")
    assert m.cyclomatic == 1
    assert m.max_depth == 0


def test_each_branch_adds_one():
    m = _one("def f(x):\n    if x:\n        return 1\n    return 0\n")
    assert m.cyclomatic == 2
    assert m.max_depth == 1


def test_nested_branches_deepen_and_multiply():
    m = _one(
        "def f(x):\n"
        "    if x > 0:\n"
        "        for i in range(x):\n"
        "            while i:\n"
        "                i -= 1\n"
    )
    # if + for + while 三个判定，嵌套三层
    assert m.cyclomatic == 4
    assert m.max_depth == 3


def test_except_handlers_count_each():
    m = _one(
        "def f():\n"
        "    try:\n"
        "        pass\n"
        "    except ValueError:\n"
        "        pass\n"
        "    except KeyError:\n"
        "        pass\n"
    )
    assert m.cyclomatic == 3  # 1 + 两个 except
    assert m.has_exception_handler is True


def test_boolean_ops_and_ternary_count():
    m = _one("def f(a, b, c):\n    return (a and b or c) if a else b\n")
    # or 是一个判定（2 值→1），三元一个；a and b 的 and 是另一个
    assert m.cyclomatic == 4


def test_comprehension_counts_for_and_ifs():
    m = _one("def f(xs):\n    return [x for x in xs if x > 0 if x < 9]\n")
    assert m.cyclomatic == 4  # 1 + 推导式 for + 两个 if


def test_match_cases_count():
    m = _one(
        "def f(x):\n"
        "    match x:\n"
        "        case 1:\n"
        "            pass\n"
        "        case 2:\n"
        "            pass\n"
    )
    assert m.cyclomatic == 3


def test_type_hint_coverage_partial():
    m = _one("def f(x: int, y):\n    return x\n")
    # (1 已注解参数 + 0 返回值) / (2 参数 + 1) = 1/3
    assert m.params == 2
    assert m.has_type_hints is False
    assert m.type_hint_coverage == 0.333


def test_type_hint_coverage_full():
    m = _one("def f(x: int, y: str) -> bool:\n    return True\n")
    assert m.has_type_hints is True
    assert m.type_hint_coverage == 1.0


def test_varargs_not_counted_in_params():
    m = _one("def f(a, *args, b=1, **kwargs):\n    return a\n")
    assert m.params == 2


def test_public_flag_follows_naming():
    assert _one("def f():\n    pass\n").is_public is True
    assert _one("def _f():\n    pass\n").is_public is False


def test_nested_function_not_counted_in_outer():
    m = _one(
        "def outer(x):\n"
        "    def inner(y):\n"
        "        if y:\n"
        "            return 1\n"
        "        return 0\n"
        "    return inner(x)\n"
    )
    # 外层不应把 inner 里的 if 算进来
    assert m.cyclomatic == 1
    assert m.max_depth == 0


def test_analyze_module_finds_methods_and_nested():
    tree = ast.parse(
        "class C:\n"
        "    def method(self):\n"
        "        pass\n"
        "    def _private(self):\n"
        "        pass\n"
        "def top():\n"
        "    def nested():\n"
        "        pass\n"
    )
    names = [m.func_name for m in analyze_module(tree)]
    assert names == ["method", "_private", "top", "nested"]


def test_async_function_supported():
    m = _one("async def f(x):\n    if x:\n        await x\n")
    assert m.cyclomatic == 2
