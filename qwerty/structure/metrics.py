"""函数级静态指标（M2 任务 1）—— 标准库 `ast` 实现，零第三方依赖。

指标口径（报告 4.2 节要引用这份定义，改口径需同步改文档）：

- ``cyclomatic``  McCabe 圈复杂度：1 + 判定节点数。判定节点含
  ``if`` / ``for`` / ``while`` / ``except`` 分支 / ``match`` case /
  ``and`` ``or`` / 三元 / 推导式的 ``for`` 与 ``if``。
- ``max_depth``   控制流嵌套最大深度，只数 ``if``/``for``/``while``/
  ``try``/``with``/``match`` 的分支体嵌套。
- ``params``      位置参数与关键字参数个数，``*args``/``**kwargs`` 不计。
- ``type_hint_coverage``  (已注解参数 + 返回值是否注解) / (参数 + 1)。
- ``has_type_hints``      覆盖率是否为 1.0。
- ``has_exception_handler`` 函数体内是否存在 ``try``。
- ``is_public``   函数名不以下划线开头。

嵌套的 ``def`` / ``class`` 不计入外层函数（各自独立统计），避免同一段
分支被算两遍；``lambda`` 是表达式而非独立可测单元，计入外层。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

__all__ = ["FunctionMetrics", "analyze_function", "analyze_module"]


@dataclass(frozen=True)
class FunctionMetrics:
    """一个函数的静态指标。"""

    path: str
    func_name: str
    lineno: int
    params: int
    cyclomatic: int
    max_depth: int
    has_type_hints: bool
    type_hint_coverage: float
    has_exception_handler: bool
    is_public: bool


class _BodyVisitor(ast.NodeVisitor):
    """统计单个函数体的 cyclomatic / max_depth / has_try，跳过嵌套定义。"""

    def __init__(self) -> None:
        self.cyclomatic = 1
        self.max_depth = 0
        self.has_try = False
        self._depth = 0

    # 嵌套定义不算进外层 —— 各自独立统计
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        pass

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        pass

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        pass

    # ---------- 控制流：分支 +1，分支体嵌套 +1 层 ----------

    def visit_If(self, node: ast.If) -> None:
        self.cyclomatic += 1
        self._into(node)

    def visit_For(self, node: ast.For) -> None:
        self.cyclomatic += 1
        self._into(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.cyclomatic += 1
        self._into(node)

    def visit_While(self, node: ast.While) -> None:
        self.cyclomatic += 1
        self._into(node)

    def visit_Try(self, node: ast.Try) -> None:
        self.has_try = True
        self._into(node)
        self.cyclomatic += len(node.handlers)

    def visit_With(self, node: ast.With) -> None:
        self._into(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._into(node)

    def visit_Match(self, node: ast.Match) -> None:
        self.cyclomatic += len(node.cases)
        self._into(node)

    # ---------- 表达式级判定节点 ----------

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.cyclomatic += len(node.values) - 1
        self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.cyclomatic += 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.cyclomatic += 1 + len(node.ifs)
        self.generic_visit(node)

    def _into(self, node: ast.AST) -> None:
        self._depth += 1
        self.max_depth = max(self.max_depth, self._depth)
        self.generic_visit(node)
        self._depth -= 1


def analyze_function(node: ast.FunctionDef | ast.AsyncFunctionDef, path: str = "<string>") -> FunctionMetrics:
    """计算单个函数的静态指标。"""
    visitor = _BodyVisitor()
    for stmt in node.body:
        visitor.visit(stmt)

    params, annotated, has_return = _signature_hints(node)
    coverage = (annotated + has_return) / (params + 1)
    return FunctionMetrics(
        path=path,
        func_name=node.name,
        lineno=node.lineno,
        params=params,
        cyclomatic=visitor.cyclomatic,
        max_depth=visitor.max_depth,
        has_type_hints=coverage == 1.0,
        type_hint_coverage=round(coverage, 3),
        has_exception_handler=visitor.has_try,
        is_public=not node.name.startswith("_"),
    )


def analyze_module(tree: ast.Module, path: str = "<string>") -> list[FunctionMetrics]:
    """计算模块内全部函数（含类方法与嵌套函数）的静态指标。"""
    results: list[FunctionMetrics] = []

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                results.append(analyze_function(node, path))
                walk(node.body)  # 嵌套函数也统计，但不并入外层
            elif isinstance(node, ast.ClassDef):
                walk(node.body)

    walk(tree.body)
    return results


def _signature_hints(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[int, int, bool]:
    """返回 (参数个数, 已注解参数个数, 返回值是否注解)。"""
    args = node.args
    positional = list(args.posonlyargs) + list(args.args)
    keyword_only = list(args.kwonlyargs)
    all_args = positional + keyword_only  # *args/**kwargs 不计入
    annotated = sum(1 for a in all_args if a.annotation is not None)
    return len(all_args), annotated, node.returns is not None
