"""缺陷易发模式规则（M2 任务 2）—— libcst Codemod 实现。

每条规则一个 Codemod 子类，规则名是稳定标识，命中后进 ``CandidateFunction.pattern_hits``。
M3 按规则名选契约模板，所以名字是跨模块接口，改名要走 PR。

规则清单（口径见各规则类 docstring）：
- ``bare-except``          裸 ``except:``，未指定异常类型
- ``except-pass``          ``except ...: pass``，静默吞掉异常
- ``mutable-default``      ``def f(x=[])``，可变默认参数跨调用共享
- ``unchecked-index``      函数内对参数下标访问，且函数没有 try / len() 保护
- ``untyped-arith-public`` 公开函数完全无类型注解且参数参与算术运算
- ``mixed-is-eq``          同一比较链里混用 ``is`` 与 ``==``
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import libcst as cst
from libcst.codemod import Codemod, CodemodContext
from libcst.metadata import PositionProvider

__all__ = [
    "PatternHit",
    "PatternCodemod",
    "BareExceptRule",
    "ExceptPassRule",
    "MutableDefaultRule",
    "UncheckedIndexRule",
    "UntypedArithPublicRule",
    "MixedIsEqRule",
    "RULES",
    "RULE_NAMES",
    "scan_source",
]


@dataclass(frozen=True)
class PatternHit:
    """一条规则命中。``lineno``/``col`` 为 1 起始行号、0 起始列号。"""

    rule: str
    lineno: int
    col: int


class PatternCodemod(Codemod):
    """规则基类：子类实现 ``transform_module_impl`` 并把命中写进 ``self.hits``。"""

    RULE_NAME: ClassVar[str] = ""
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, context: CodemodContext | None = None) -> None:
        super().__init__(context if context is not None else CodemodContext())
        self.hits: list[PatternHit] = []

    def record(self, node: cst.CSTNode) -> None:
        pos = self.get_metadata(PositionProvider, node)
        self.hits.append(PatternHit(self.RULE_NAME, pos.start.line, pos.start.column))

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:  # pragma: no cover
        raise NotImplementedError


class BareExceptRule(PatternCodemod):
    """裸 ``except:`` —— 会连 KeyboardInterrupt 一起吞掉，且掩盖真实异常类型。"""

    RULE_NAME = "bare-except"

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self

        class _V(cst.CSTVisitor):
            def visit_ExceptHandler(self, node: cst.ExceptHandler) -> None:
                if node.type is None:
                    outer.record(node)

        tree.visit(_V())
        return tree


class ExceptPassRule(PatternCodemod):
    """``except ...: pass``（或 ``...``）—— 异常被静默吞掉，缺陷难以定位。"""

    RULE_NAME = "except-pass"

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self

        class _V(cst.CSTVisitor):
            def visit_ExceptHandler(self, node: cst.ExceptHandler) -> None:
                if _suite_is_pass(node.body):
                    outer.record(node)

        tree.visit(_V())
        return tree


class MutableDefaultRule(PatternCodemod):
    """可变默认参数 —— 默认值在函数定义时求值一次，跨调用共享同一对象。"""

    RULE_NAME = "mutable-default"

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self

        class _V(cst.CSTVisitor):
            def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
                for param in _all_params(node):
                    if _is_mutable_default(param.default):
                        outer.record(param.name)

        tree.visit(_V())
        return tree


class UncheckedIndexRule(PatternCodemod):
    """未做边界检查的下标访问（启发式）。

    判据：函数体内对参数做 ``x[i]`` 形式的单元素下标访问（切片不算，Python 切片
    不会抛 IndexError），且整个函数体内没有任何 ``try`` 块、也没有调用 ``len(...)``。
    这是粗粒度近似——``len()`` 可能并非用于边界检查；宁可漏报也不过度误报。
    """

    RULE_NAME = "unchecked-index"

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self

        class _Scope:
            __slots__ = ("params", "guarded", "hits")

            def __init__(self, params: set[str]) -> None:
                self.params = params
                self.guarded = False
                self.hits: list[cst.Subscript] = []

        class _V(cst.CSTVisitor):
            def __init__(self) -> None:
                self.stack: list[_Scope] = []

            def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
                self.stack.append(_Scope(_param_names(node)))

            def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
                scope = self.stack.pop()
                if scope.hits and not scope.guarded:
                    for sub in scope.hits:
                        outer.record(sub)

            def visit_Try(self, node: cst.Try) -> None:
                if self.stack:
                    self.stack[-1].guarded = True

            def visit_Call(self, node: cst.Call) -> None:
                if (
                    self.stack
                    and isinstance(node.func, cst.Name)
                    and node.func.value == "len"
                ):
                    self.stack[-1].guarded = True

            def visit_Subscript(self, node: cst.Subscript) -> None:
                if not self.stack:
                    return
                scope = self.stack[-1]
                if not (isinstance(node.value, cst.Name) and node.value.value in scope.params):
                    return
                if any(isinstance(el.slice, cst.Index) for el in node.slice):
                    scope.hits.append(node)

        tree.visit(_V())
        return tree


class UntypedArithPublicRule(PatternCodemod):
    """无类型注解且入参参与算术运算的公开函数。

    "无类型注解" 取严格口径：函数签名里参数与返回值**全都没有**注解。
    "参与算术运算" 看 ``+ - * / // % **`` 二元运算或 ``+=`` 等增量赋值里出现参数名。
    """

    RULE_NAME = "untyped-arith-public"

    _ARITH_OPS = (
        cst.Add, cst.Subtract, cst.Multiply, cst.Divide,
        cst.FloorDivide, cst.Modulo, cst.Power, cst.MatrixMultiply,
    )
    _AUG_OPS = (
        cst.AddAssign, cst.SubtractAssign, cst.MultiplyAssign, cst.DivideAssign,
        cst.FloorDivideAssign, cst.ModuloAssign, cst.PowerAssign,
        cst.MatrixMultiplyAssign,
    )

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self
        arith_ops = self._ARITH_OPS
        aug_ops = self._AUG_OPS

        class _V(cst.CSTVisitor):
            def __init__(self) -> None:
                self.stack: list[dict] = []

            def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
                params = _param_names(node)
                self.stack.append({
                    "params": params,
                    "untyped": not _any_annotation(node),
                    "public": not node.name.value.startswith("_"),
                    "arith": False,
                })

            def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
                ctx = self.stack.pop()
                if ctx["public"] and ctx["untyped"] and ctx["arith"]:
                    outer.record(original_node.name)

            def visit_BinaryOperation(self, node: cst.BinaryOperation) -> None:
                if not self.stack or not isinstance(node.operator, arith_ops):
                    return
                if _name_refs(node.left) & self.stack[-1]["params"] or _name_refs(node.right) & self.stack[-1]["params"]:
                    self.stack[-1]["arith"] = True

            def visit_AugAssign(self, node: cst.AugAssign) -> None:
                if not self.stack or not isinstance(node.operator, aug_ops):
                    return
                if isinstance(node.target, cst.Name) and node.target.value in self.stack[-1]["params"]:
                    self.stack[-1]["arith"] = True

        tree.visit(_V())
        return tree


class MixedIsEqRule(PatternCodemod):
    """同一比较链里混用 ``is``/``is not`` 与 ``==``/``!=``，语义有歧义。"""

    RULE_NAME = "mixed-is-eq"

    def transform_module_impl(self, tree: cst.Module) -> cst.Module:
        outer = self

        class _V(cst.CSTVisitor):
            def visit_Comparison(self, node: cst.Comparison) -> None:
                ops = [target.operator for target in node.comparisons]
                has_identity = any(isinstance(o, (cst.Is, cst.IsNot)) for o in ops)
                has_equality = any(isinstance(o, (cst.Equal, cst.NotEqual)) for o in ops)
                if has_identity and has_equality:
                    outer.record(node)

        tree.visit(_V())
        return tree


RULES: tuple[type[PatternCodemod], ...] = (
    BareExceptRule,
    ExceptPassRule,
    MutableDefaultRule,
    UncheckedIndexRule,
    UntypedArithPublicRule,
    MixedIsEqRule,
)
RULE_NAMES: tuple[str, ...] = tuple(rule.RULE_NAME for rule in RULES)


def scan_source(source: str, *, rules: tuple[type[PatternCodemod], ...] = RULES) -> list[PatternHit]:
    """对一段源码跑全部规则，按 (行, 列, 规则名) 排序返回命中。"""
    module = cst.parse_module(source)
    hits: list[PatternHit] = []
    for rule_cls in rules:
        rule = rule_cls()
        rule.transform_module(module)
        hits.extend(rule.hits)
    hits.sort(key=lambda h: (h.lineno, h.col, h.rule))
    return hits


# ---------- 辅助 ----------

def _suite_is_pass(suite: cst.BaseSuite) -> bool:
    """except 体是否只有一条 pass / ... 语句。"""
    if isinstance(suite, cst.IndentedBlock):
        stmts = list(suite.body)
        if len(stmts) != 1 or not isinstance(stmts[0], cst.SimpleStatementLine):
            return False
        small = list(stmts[0].body)
    elif isinstance(suite, cst.SimpleStatementSuite):
        small = list(suite.body)
    else:
        return False
    if len(small) != 1:
        return False
    stmt = small[0]
    if isinstance(stmt, cst.Pass):
        return True
    return isinstance(stmt, cst.Expr) and isinstance(stmt.value, cst.Ellipsis)


def _all_params(node: cst.FunctionDef) -> list[cst.Param]:
    p = node.params
    out = list(p.posonly_params) + list(p.params) + list(p.kwonly_params)
    if isinstance(p.star_arg, cst.Param):
        out.append(p.star_arg)
    if p.star_kwarg is not None:
        out.append(p.star_kwarg)
    return out


def _param_names(node: cst.FunctionDef) -> set[str]:
    return {p.name.value for p in _all_params(node)}


def _is_mutable_default(node: object) -> bool:
    if isinstance(node, (cst.List, cst.Dict, cst.Set, cst.ListComp, cst.DictComp, cst.SetComp)):
        return True
    if isinstance(node, cst.Call) and isinstance(node.func, cst.Name):
        return node.func.value in {"list", "dict", "set", "bytearray"}
    return False


def _any_annotation(node: cst.FunctionDef) -> bool:
    """函数签名里是否存在任意类型注解。"""
    if node.returns is not None:
        return True
    return any(p.annotation is not None for p in _all_params(node))


def _name_refs(node: cst.BaseExpression) -> set[str]:
    names: set[str] = set()

    class _C(cst.CSTVisitor):
        def visit_Name(self, n: cst.Name) -> None:
            names.add(n.value)

    node.visit(_C())
    return names
