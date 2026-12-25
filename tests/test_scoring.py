from evominer.structure.metrics import analyze_function
from evominer.structure.scoring import (
    UNEXECUTED_FACTOR,
    WEIGHTS,
    blend_churn,
    score_function,
)
import ast


def _metrics(source: str):
    tree = ast.parse(source)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    return analyze_function(fn)


SIMPLE = "def f(x):\n    return x\n"


def test_weights_sum_to_one():
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9


def test_trivial_function_only_pays_baseline_and_type_penalty():
    # 完全注解的平凡函数只剩 cyclomatic 基线 1/30 的贡献
    typed = score_function(_metrics("def f(x: int) -> int:\n    return x\n"))
    assert abs(typed.static - WEIGHTS["cyclomatic"] * (1 / 30) * 100) < 0.01

    # 少了注解就要多付 type_hints 权重
    untyped = score_function(_metrics(SIMPLE))
    assert abs(untyped.static - typed.static - WEIGHTS["type_hints"] * 100) < 0.01


def test_untyped_function_scores_higher_than_typed():
    typed = _metrics("def f(x: int) -> int:\n    return x\n")
    untyped = _metrics("def f(x):\n    return x\n")
    assert (score_function(untyped).static > score_function(typed).static)


def test_pattern_hits_raise_score():
    m = _metrics("def f(x):\n    return x\n")
    assert (score_function(m, pattern_hits=("a", "b", "c")).static
            > score_function(m, pattern_hits=("a",)).static)


def test_pattern_hits_saturate_at_three():
    m = _metrics("def f(x):\n    return x\n")
    three = score_function(m, pattern_hits=("a", "b", "c"))
    many = score_function(m, pattern_hits=("a", "b", "c", "d", "e"))
    assert three.static == many.static


def test_unexecuted_is_damped():
    m = _metrics("def f(x):\n    if x:\n        return 1\n    return 0\n")
    on = score_function(m, executed_at_runtime=True)
    off = score_function(m, executed_at_runtime=False)
    assert off.final == on.final * UNEXECUTED_FACTOR


def test_churn_monotone_and_bounded():
    values = [blend_churn(c) for c in (0, 1, 10, 100, 10_000, 10 ** 9)]
    assert values == sorted(values)
    assert values[0] == 0.5
    assert values[-1] <= 1.5
    assert blend_churn(100) == 1.0


def test_score_is_not_inf_on_nasty_input():
    # 恶劣指标也不该溢出或除零
    b = score_function(_metrics(SIMPLE), pattern_hits=tuple("x" * 50), churn=10 ** 12)
    assert 0.0 <= b.final < 1e6
