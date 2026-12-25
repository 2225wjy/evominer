import ast

from evominer.structure.metrics import analyze_function, analyze_module


def _one(source: str):
    """取源码里的第一个函数定义的指标。走 analyze_module 公开入口，
    这样方法/模块函数的上下文判断（剔除 self）也被真实覆盖到。"""
    results = analyze_module(ast.parse(source))
    assert results, "测试源码里应至少有一个函数定义"
    return results[0]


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


# ---------- 回归：PR #1 评审（docs/reviews/PR1-M2-评审.md） ----------

def test_self_and_cls_excluded_from_annotation_coverage():
    """方法的 self/cls 按惯例不写注解，计入分母会让覆盖率永远到不了 1.0。

    评审实测 jinja 759 个函数里 542 个纯粹因为是类方法被误罚，
    使 score 退化成"方法高于模块函数"的噪声。
    """
    method = _one("class C:\n    def f(self, x: int) -> int:\n        return x\n")
    classmethod_ = _one("class C:\n    @classmethod\n    def f(cls, x: int) -> int:\n        return x\n")
    top_level = _one("def f(x: int) -> int:\n    return x\n")

    # 三者注解都完整，score 差距只应来自 self/cls —— 修好后必须都是 1.0
    assert method.has_type_hints is True
    assert method.type_hint_coverage == 1.0
    assert classmethod_.has_type_hints is True
    assert classmethod_.type_hint_coverage == 1.0
    assert top_level.type_hint_coverage == 1.0
    # self 不计入参数个数
    assert method.params == 1


def test_self_excluded_but_missing_hint_still_detected():
    """剔除 self 后，真正的漏注解仍然要能被抓到。"""
    m = _one("class C:\n    def f(self, x, y: int) -> int:\n        return y\n")
    assert m.params == 2
    assert m.has_type_hints is False
    # (1 个已注解参数 + 返回值) / (2 个参数 + 1) = 2/3
    assert abs(m.type_hint_coverage - 2 / 3) < 0.01


def test_plain_self_without_annotations_not_confused_with_classmethod():
    """只有首参名字是 self/cls 才剔除，不能误伤普通函数的同名参数。"""
    m = _one("def f(self: int, x: int) -> int:\n    return x\n")
    # 模块级函数的 self 是普通参数，要计入
    assert m.params == 2
    assert m.has_type_hints is True


def test_analyze_module_finds_conditional_defs():
    """写在 if/else/try 分支里的 def 也必须被收集。

    评审实测 jinja 版本兼容层这种写法漏了 27/759（3.6%）。
    """
    tree = ast.parse(
        "import sys\n"
        "if sys.version_info >= (3, 11):\n"
        "    def new_way():\n"
        "        pass\n"
        "else:\n"
        "    def old_way():\n"
        "        pass\n"
        "try:\n"
        "    import ujson\n"
        "    def dumps():\n"
        "        pass\n"
        "except ImportError:\n"
        "    def dumps():\n"
        "        pass\n"
    )
    names = [m.func_name for m in analyze_module(tree)]
    assert names.count("dumps") == 2
    assert "new_way" in names and "old_way" in names
    assert len(names) == 4


def test_analyze_module_output_order_is_stable_source_order():
    """ast.walk 是 BFS，必须按源码位置排回顺序，否则候选清单不可复现。"""
    src = (
        "def a():\n"
        "    def b():\n"
        "        pass\n"
        "def c():\n"
        "    pass\n"
    )
    first = [m.func_name for m in analyze_module(ast.parse(src))]
    second = [m.func_name for m in analyze_module(ast.parse(src))]
    assert first == second == ["a", "b", "c"]


def test_end_lineno_spans_whole_function():
    m = _one("def f(x):\n    y = x + 1\n    return y\n")
    assert m.lineno == 1
    assert m.end_lineno == 3
