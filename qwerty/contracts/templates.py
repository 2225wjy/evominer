"""契约模板库：从静态证据生成可审计的 icontract 候选契约。

第一版只生成函数契约 ``require``（前置条件）与 ``ensure``（后置条件），
类不变式 ``invariant`` 需要类级上下文，留到后续切片实现。契约来源按可信度分层：

- ``type_annotation`` → ``high``：类型注解是显式的开发契约；
- ``assert`` → ``medium``：只提升函数入口处、无条件的断言，避免把分支里的
  运行期检查误当成前置条件；
- ``docstring`` → ``low``：自然语言存在歧义，只识别少量明确的规则模板。

生成结果只描述候选契约，不代表原函数一定有错。后续 crosshair 给出反例后，
仍需判断是真 bug 还是契约写错。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Final, Literal

from ..types import Confidence

ContractKind = Literal["require", "ensure"]
ContractOrigin = Literal["type_annotation", "assert", "docstring"]

__all__ = [
    "ContractKind",
    "ContractOrigin",
    "ContractCandidate",
    "FunctionContracts",
    "ORIGIN_CONFIDENCE",
    "extract_function_contracts",
]

#: 来源与置信度的固定映射，报告统计和后续排序都引用这一张表。
ORIGIN_CONFIDENCE: Final[dict[ContractOrigin, Confidence]] = {
    "type_annotation": "high",
    "assert": "medium",
    "docstring": "low",
}


@dataclass(frozen=True)
class ContractCandidate:
    """一条尚未注入的 icontract 契约。

    ``predicate`` 是完整的 lambda 表达式，例如
    ``lambda x: isinstance(x, int)``；``evidence`` 保留原注解、断言或
    docstring 行，便于在报告里解释每条契约从哪里来。
    """

    kind: ContractKind
    predicate: str
    origin: ContractOrigin
    confidence: Confidence
    evidence: str

    def render_decorator(self, alias: str = "icontract") -> str:
        """返回单行装饰器源码，供 libcst 注入阶段解析。"""
        if not _IDENTIFIER.fullmatch(alias):
            raise ValueError(f"icontract 模块别名不是合法标识符：{alias!r}")
        return f"@{alias}.{self.kind}({self.predicate})"


@dataclass(frozen=True)
class FunctionContracts:
    """一个函数及其全部候选契约。

    ``lineno`` 与 ``ast`` / M2 ``CandidateFunction`` 的行号口径一致，
    指向 ``def`` 所在行；同名嵌套函数靠行号区分。
    """

    func_name: str
    lineno: int
    contracts: tuple[ContractCandidate, ...]


_IDENTIFIER: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

#: 已知语义、可在运行时安全用于 isinstance 的内建类型。
_BUILTIN_TYPES: Final = frozenset(
    {
        "bool",
        "bytearray",
        "bytes",
        "complex",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "set",
        "str",
        "tuple",
    }
)

#: 只检查容器种类，不对元素递归生成谓词，避免契约体积失控。
_CONTAINER_TYPES: Final = {
    "List": "list",
    "Set": "set",
    "Tuple": "tuple",
    "Dict": "dict",
    "FrozenSet": "frozenset",
    "list": "list",
    "set": "set",
    "tuple": "tuple",
    "dict": "dict",
    "frozenset": "frozenset",
    "typing.Dict": "dict",
    "typing.FrozenSet": "frozenset",
    "typing.List": "list",
    "typing.Set": "set",
    "typing.Tuple": "tuple",
}


def _annotation_predicate(expr: ast.expr, variable: str) -> str | None:
    """把保守支持的类型注解翻译成运行时谓词；不支持则返回 ``None``。"""
    if isinstance(expr, ast.Name) and expr.id in _BUILTIN_TYPES:
        return f"isinstance({variable}, {expr.id})"
    if isinstance(expr, ast.Constant) and expr.value is None:
        return f"{variable} is None"
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        left = _annotation_predicate(expr.left, variable)
        right = _annotation_predicate(expr.right, variable)
        if left and right:
            # PEP 604 的 ``T | None`` 与 Optional[T] 保持同一种可读顺序。
            if right == f"{variable} is None":
                return f"({right} or {left})"
            return f"({left} or {right})"
        return None
    if isinstance(expr, ast.Subscript):
        origin = ast.unparse(expr.value)
        if origin in {"Annotated", "typing.Annotated"}:
            first = expr.slice.elts[0] if isinstance(expr.slice, ast.Tuple) else expr.slice
            return _annotation_predicate(first, variable)
        if origin in {"Optional", "typing.Optional"}:
            inner = expr.slice
            if isinstance(inner, ast.Tuple) and len(inner.elts) == 1:
                inner = inner.elts[0]
            if not isinstance(inner, ast.expr):
                return None
            predicate = _annotation_predicate(inner, variable)
            return f"({variable} is None or {predicate})" if predicate else None
        if origin in {"Union", "typing.Union"}:
            items = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
            predicates = [_annotation_predicate(item, variable) for item in items]
            if predicates and all(predicates):
                return "(" + " or ".join(item for item in predicates if item) + ")"
            return None
        container = _CONTAINER_TYPES.get(origin)
        if container:
            return f"isinstance({variable}, {container})"
    return None


def _candidate(
    kind: ContractKind,
    predicate: str,
    origin: ContractOrigin,
    evidence: str,
) -> ContractCandidate:
    return ContractCandidate(
        kind=kind,
        predicate=predicate,
        origin=origin,
        confidence=ORIGIN_CONFIDENCE[origin],
        evidence=evidence,
    )


def _arguments(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[list[ast.arg], list[ast.arg]]:
    """返回（可生成契约的普通参数，*args/**kwargs 的参数名占位）。"""
    args = node.args
    ordinary = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    variadic = [item for item in (args.vararg, args.kwarg) if item is not None]
    return ordinary, variadic


def _from_annotations(
    node: ast.FunctionDef | ast.AsyncFunctionDef, is_method: bool
) -> list[ContractCandidate]:
    """从参数和返回值注解生成高置信度候选契约。"""
    ordinary, _ = _arguments(node)
    positional = list(node.args.posonlyargs) + list(node.args.args)
    method_receiver = positional[0].arg if is_method and positional else None
    result: list[ContractCandidate] = []

    for arg in ordinary:
        # self/cls 是接收者约定，不把其注解当成调用方必须满足的前置条件。
        if arg.arg == method_receiver and arg.arg in {"self", "cls"}:
            continue
        if arg.annotation is None:
            continue
        predicate = _annotation_predicate(arg.annotation, arg.arg)
        if predicate is None:
            continue
        result.append(
            _candidate(
                "require",
                f"lambda {arg.arg}: {predicate}",
                "type_annotation",
                f"{arg.arg}: {ast.unparse(arg.annotation)}",
            )
        )

    if node.returns is not None:
        predicate = _annotation_predicate(node.returns, "result")
        if predicate is not None:
            result.append(
                _candidate(
                    "ensure",
                    f"lambda result: {predicate}",
                    "type_annotation",
                    f"-> {ast.unparse(node.returns)}",
                )
            )
    return result


_PURE_BUILTINS: Final = frozenset(
    {
        "abs",
        "all",
        "any",
        "bool",
        "bytes",
        "dict",
        "float",
        "frozenset",
        "int",
        "isinstance",
        "issubclass",
        "len",
        "list",
        "max",
        "min",
        "range",
        "round",
        "set",
        "str",
        "sum",
        "tuple",
    }
)

_ALLOWED_PURE_NODES: Final = (
    ast.BoolOp,
    ast.BinOp,
    ast.Call,
    ast.Compare,
    ast.Constant,
    ast.Dict,
    ast.List,
    ast.Name,
    ast.Set,
    ast.Slice,
    ast.Subscript,
    ast.Tuple,
    ast.UnaryOp,
    ast.boolop,
    ast.cmpop,
    ast.operator,
    ast.unaryop,
    ast.Load,
)


def _pure_contract_test(test: ast.expr, allowed_names: frozenset[str]) -> bool:
    """判断断言能否安全地移动到函数入口。

    只允许参数、常量、容器字面量与白名单纯函数；属性访问、方法调用等可能
    依赖函数体内状态或产生副作用，宁可不提升。
    """
    pending: list[ast.AST] = [test]
    while pending:
        current = pending.pop()
        if not isinstance(current, _ALLOWED_PURE_NODES):
            return False
        if isinstance(current, ast.Name):
            if current.id not in allowed_names and current.id not in _PURE_BUILTINS:
                return False
        if isinstance(current, ast.Call):
            if not isinstance(current.func, ast.Name) or current.func.id not in _PURE_BUILTINS:
                return False
        pending.extend(ast.iter_child_nodes(current))
    return True


def _from_leading_asserts(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ContractCandidate]:
    """只把 docstring 之后、首条普通语句之前的 assert 提升为 require。"""
    ordinary, variadic = _arguments(node)
    allowed = frozenset(arg.arg for arg in ordinary)
    variadic_names = frozenset(arg.arg for arg in variadic)
    result: list[ContractCandidate] = []
    first = True

    for stmt in node.body:
        if first and isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) \
                and isinstance(stmt.value.value, str):
            first = False
            continue
        first = False
        if not isinstance(stmt, ast.Assert):
            break
        if not _pure_contract_test(stmt.test, allowed):
            continue
        loaded = {
            child.id
            for child in ast.walk(stmt.test)
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load)
        }
        if loaded & variadic_names:
            continue
        used = [arg.arg for arg in ordinary if arg.arg in loaded]
        if not used:
            continue
        expression = ast.unparse(stmt.test)
        result.append(
            _candidate(
                "require",
                f"lambda {', '.join(used)}: {expression}",
                "assert",
                f"assert {expression}",
            )
        )
    return result


_NUMBER: Final = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"

#: (规则名, 正则, 谓词模板)。命名组 ``p`` 是参数，``n`` 是数值字面量。
_DOCSTRING_RULES: Final = (
    (
        "non-empty",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+non[- ]?empty\b",
        "lambda {p}: len({p}) > 0",
    ),
    (
        "non-negative",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+non[- ]?negative\b",
        "lambda {p}: {p} >= 0",
    ),
    (
        "positive",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+positive\b",
        "lambda {p}: {p} > 0",
    ),
    (
        "negative",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+negative\b",
        "lambda {p}: {p} < 0",
    ),
    (
        "not-none",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+not\s+be\s+(?:none|null)\b",
        "lambda {p}: {p} is not None",
    ),
    (
        "integer",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+an?\s+(?:integer|int)\b",
        "lambda {p}: isinstance({p}, int)",
    ),
    (
        "string",
        r"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+an?\s+(?:string|str)\b",
        "lambda {p}: isinstance({p}, str)",
    ),
    (
        "greater-than",
        rf"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+greater\s+than\s+(?P<n>{_NUMBER})\b",
        "lambda {p}: {p} > {n}",
    ),
    (
        "at-least",
        rf"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+at\s+least\s+(?P<n>{_NUMBER})\b",
        "lambda {p}: {p} >= {n}",
    ),
    (
        "less-than",
        rf"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+less\s+than\s+(?P<n>{_NUMBER})\b",
        "lambda {p}: {p} < {n}",
    ),
    (
        "at-most",
        rf"^(?P<p>[A-Za-z_]\w*)\s+(?:must|should)\s+be\s+at\s+most\s+(?P<n>{_NUMBER})\b",
        "lambda {p}: {p} <= {n}",
    ),
)


def _docstring_lines(text: str) -> list[str]:
    """把 Sphinx/Google 风格单行参数说明归一成 ``参数 must ...``。"""
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().strip("`").strip()
        if not line:
            continue
        sphinx = re.match(
            r"^:param\s+(?:[A-Za-z_][\w.]*\s+)?(?P<p>[A-Za-z_]\w*)\s*:\s*(?P<rest>.+)$",
            line,
        )
        named = re.match(
            r"^(?P<p>[A-Za-z_]\w*)\s*:\s*(?P<rest>(?:must|should|has to)\b.+)$",
            line,
            re.IGNORECASE,
        )
        if sphinx:
            line = f"{sphinx.group('p')} {sphinx.group('rest')}"
        elif named:
            line = f"{named.group('p')} {named.group('rest')}"
        lines.append(line)
    return lines


def _from_docstring(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ContractCandidate]:
    """只识别明确点名参数的低置信度英文约束，避免猜测自然语言语义。"""
    text = ast.get_docstring(node, clean=True)
    if not text:
        return []
    ordinary, _ = _arguments(node)
    params = {arg.arg for arg in ordinary if arg.arg not in {"self", "cls"}}
    result: list[ContractCandidate] = []
    for line in _docstring_lines(text):
        # 同一行可能写多个句子，例如 “x must be positive. y must be non-empty.”
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            normalized = sentence.strip().rstrip(".;").strip()
            for code, pattern, template in _DOCSTRING_RULES:
                matched = re.match(pattern, normalized, re.IGNORECASE)
                if not matched or matched.group("p") not in params:
                    continue
                values = matched.groupdict()
                if values.get("n") is not None:
                    try:
                        number = ast.literal_eval(values["n"])
                    except (SyntaxError, ValueError):
                        continue
                    if isinstance(number, bool) or not isinstance(number, (int, float)):
                        continue
                    values["n"] = repr(number)
                    # 防止 -0.0 之类的写法在 z3 谓词里引入意外类型。
                    if isinstance(number, float) and not (number == number and abs(number) != float("inf")):
                        continue
                predicate = template.format(**values)
                result.append(
                    _candidate(
                        "require",
                        predicate,
                        "docstring",
                        f"{sentence.strip()} [{code}]",
                    )
                )
                break
    return result


def _merge(groups: tuple[list[ContractCandidate], ...]) -> tuple[ContractCandidate, ...]:
    """按来源可信度从高到低去重，同一谓词只保留证据最强的一条。"""
    merged: list[ContractCandidate] = []
    seen: set[tuple[ContractKind, str]] = set()
    for group in groups:
        for candidate in group:
            key = (candidate.kind, candidate.predicate)
            if key not in seen:
                seen.add(key)
                merged.append(candidate)
    return tuple(merged)


def extract_function_contracts(
    source: str,
    *,
    func_name: str | None = None,
    lineno: int | None = None,
) -> tuple[FunctionContracts, ...]:
    """从一份 Python 源码中提取候选契约。

    可按函数名与 ``def`` 行号筛选；不筛选时按源码顺序返回所有至少有
    一条候选契约的函数。语法错误由 ``ast.parse`` 直接抛出。
    """
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    functions.sort(key=lambda item: (item.lineno, item.col_offset))

    result: list[FunctionContracts] = []
    for node in functions:
        if func_name is not None and node.name != func_name:
            continue
        if lineno is not None and node.lineno != lineno:
            continue
        is_method = isinstance(parents.get(node), ast.ClassDef)
        contracts = _merge(
            (
                _from_annotations(node, is_method),
                _from_leading_asserts(node),
                _from_docstring(node),
            )
        )
        if contracts:
            result.append(FunctionContracts(node.name, node.lineno, contracts))
    return tuple(result)
