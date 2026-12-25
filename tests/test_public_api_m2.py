"""M2 程序结构分析公共接口契约测试。

`test_structure_metrics.py` / `test_scoring.py` 已覆盖主要口径；这里补公共入口
`analyze_module` / `analyze_function` 在异步语法与嵌套定义上的边界行为，
以及 `score_function` 返回的 ScoreBreakdown 自洽性（notebook 直接引用这些字段）。
"""

import ast

from evominer.structure.metrics import analyze_function, analyze_module
from evominer.structure.scoring import blend_churn, score_function


def test_nested_async_def_and_nested_class_do_not_leak_into_outer_function():
    source = (
        "def outer():\n"
        "    async def inner():\n"
        "        if True:\n"
        "            return 1\n"
        "        return 0\n"
        "    class Local:\n"
        "        def method(self, x: int) -> int:\n"
        "            for item in range(3):\n"
        "                pass\n"
        "            return x\n"
        "    return inner\n"
    )
    by_name = {m.func_name: m for m in analyze_module(ast.parse(source), "demo.py")}
    assert set(by_name) == {"outer", "inner", "method"}

    assert by_name["outer"].cyclomatic == 1, "嵌套的 async def / class 各自独立统计"
    assert by_name["outer"].max_depth == 0
    assert by_name["outer"].type_hint_coverage == 0.0

    assert by_name["inner"].cyclomatic == 2 and by_name["inner"].max_depth == 1
    assert by_name["method"].cyclomatic == 2 and by_name["method"].max_depth == 1
    assert by_name["method"].type_hint_coverage == 1.0, "类内方法的 self 不计入注解覆盖率分母"
    assert by_name["method"].path == "demo.py"


def test_async_for_and_async_with_add_complexity_and_depth():
    source = (
        "async def consume(source, lock):\n"
        "    async with lock:\n"
        "        async for item in source:\n"
        "            if item:\n"
        "                yield item\n"
    )
    [m] = analyze_module(ast.parse(source), "demo.py")
    assert m.func_name == "consume"
    assert m.cyclomatic == 3, "async for 与 if 各 +1，async with 只增加嵌套深度"
    assert m.max_depth == 3
    assert m.has_exception_handler is False


def test_analyze_function_public_defaults_path_and_helper_flag():
    node = ast.parse("def _helper(x):\n    return x\n").body[0]
    m = analyze_function(node)
    assert m.path == "<string>"
    assert m.is_public is False
    assert m.params == 1
    assert m.type_hint_coverage == 0.0
    assert m.has_type_hints is False


def test_score_breakdown_is_self_consistent_and_churn_anchors_match_docs():
    node = ast.parse("def f(a, b):\n    if a:\n        return b\n    return a\n").body[0]
    m = analyze_function(node)
    for churn, executed in ((0, False), (100, True), (10_000, True)):
        b = score_function(m, pattern_hits=("bare-except",), churn=churn,
                           executed_at_runtime=executed)
        # static 展示时四舍五入到两位，final 由未舍入的中间值算出，允许分位级误差
        assert abs(b.final - b.static * b.churn_factor * b.runtime_factor) <= 0.05

    # 文档承诺的三个锚点：churn=0 → 0.5，churn=100 → 1.0，趋近无穷封顶 1.5
    assert blend_churn(0) == 0.5
    assert blend_churn(100) == 1.0
    assert blend_churn(10**9) == 1.5
