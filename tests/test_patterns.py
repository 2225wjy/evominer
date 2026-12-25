"""缺陷易发模式规则测试（issue #4）。每条规则 ≥2 正例 + ≥2 反例。"""

from evominer.structure.patterns import RULE_NAMES, RULES, scan_source


def _rules(source: str) -> set[str]:
    return {h.rule for h in scan_source(source)}


# ---------- bare-except ----------

def test_bare_except_positive():
    assert "bare-except" in _rules("try:\n    run()\nexcept:\n    pass\n")
    assert "bare-except" in _rules("try:\n    run()\nexcept:\n    log()\n")


def test_bare_except_negative():
    assert "bare-except" not in _rules("try:\n    run()\nexcept ValueError:\n    raise\n")
    assert "bare-except" not in _rules(
        "try:\n    run()\nexcept (ValueError, KeyError):\n    log()\n"
    )


# ---------- except-pass ----------

def test_except_pass_positive():
    assert "except-pass" in _rules("try:\n    run()\nexcept Exception:\n    pass\n")
    assert "except-pass" in _rules("try:\n    run()\nexcept Exception:\n    ...\n")


def test_except_pass_negative():
    assert "except-pass" not in _rules("try:\n    run()\nexcept Exception:\n    raise\n")
    assert "except-pass" not in _rules("try:\n    run()\nexcept Exception:\n    log()\n")
    # 有实际处理逻辑就不算吞异常
    assert "except-pass" not in _rules(
        "try:\n    run()\nexcept Exception:\n    log()\n    pass\n"
    )


# ---------- mutable-default ----------

def test_mutable_default_positive():
    assert "mutable-default" in _rules("def f(x=[]):\n    pass\n")
    assert "mutable-default" in _rules("def f(x={}, y=set()):\n    pass\n")
    assert "mutable-default" in _rules("def f(*, x=[1], y={}):\n    pass\n")


def test_mutable_default_negative():
    assert "mutable-default" not in _rules("def f(x=None):\n    pass\n")
    assert "mutable-default" not in _rules("def f(x=()):\n    pass\n")
    assert "mutable-default" not in _rules("def f(x=0, y=''):\n    pass\n")


# ---------- unchecked-index ----------

def test_unchecked_index_positive():
    assert "unchecked-index" in _rules("def f(xs, i):\n    return xs[i]\n")
    assert "unchecked-index" in _rules("def f(xs):\n    return xs[0]\n")


def test_unchecked_index_negative():
    guard = "def f(xs, i):\n    if i < len(xs):\n        return xs[i]\n"
    assert "unchecked-index" not in _rules(guard)
    caught = "def f(xs, i):\n    try:\n        return xs[i]\n    except IndexError:\n        return None\n"
    assert "unchecked-index" not in _rules(caught)
    # 切片不抛 IndexError，不触发
    assert "unchecked-index" not in _rules("def f(xs):\n    return xs[1:3]\n")
    # 非参数的下标不触发
    assert "unchecked-index" not in _rules("def f():\n    xs = [1, 2]\n    return xs[0]\n")


# ---------- untyped-arith-public ----------

def test_untyped_arith_public_positive():
    assert "untyped-arith-public" in _rules("def add(a, b):\n    return a + b\n")
    assert "untyped-arith-public" in _rules("def scale(x):\n    x *= 2\n    return x\n")


def test_untyped_arith_public_negative():
    typed = "def add(a: int, b: int) -> int:\n    return a + b\n"
    assert "untyped-arith-public" not in _rules(typed)
    private = "def _add(a, b):\n    return a + b\n"
    assert "untyped-arith-public" not in _rules(private)
    no_arith = "def show(a, b):\n    return a\n"
    assert "untyped-arith-public" not in _rules(no_arith)
    # 有注解但只有参数无返回值也算有注解 → 不触发
    partial = "def add(a: int, b: int):\n    return a + b\n"
    assert "untyped-arith-public" not in _rules(partial)


# ---------- mixed-is-eq ----------

def test_mixed_is_eq_positive():
    assert "mixed-is-eq" in _rules("def f(a, b, c):\n    return a == b is c\n")
    assert "mixed-is-eq" in _rules("def f(a, b):\n    return a is not None == b\n")


def test_mixed_is_eq_negative():
    assert "mixed-is-eq" not in _rules("def f(a, b):\n    return a is b\n")
    assert "mixed-is-eq" not in _rules("def f(a, b):\n    return a == b\n")
    # 布尔运算符连接的两个独立比较，不算同一条比较链
    assert "mixed-is-eq" not in _rules(
        "def f(a, b):\n    return a is b and a == b\n"
    )


# ---------- 注册表与形状 ----------

def test_six_rules_registered_with_unique_names():
    assert len(RULES) >= 5
    assert len(set(RULE_NAMES)) == len(RULE_NAMES)
    assert RULE_NAMES == (
        "bare-except", "except-pass", "mutable-default",
        "unchecked-index", "untyped-arith-public", "mixed-is-eq",
    )


def test_scan_source_sorted_and_positioned():
    hits = scan_source("try:\n    x()\nexcept:\n    pass\n")
    keys = [(h.lineno, h.col, h.rule) for h in hits]
    assert keys == sorted(keys)
    assert all(h.lineno >= 1 and h.col >= 0 for h in hits)


def test_clean_source_has_no_hits():
    assert scan_source("def f(x: int) -> int:\n    return x\n") == []
