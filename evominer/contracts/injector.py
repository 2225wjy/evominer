"""用 libcst 将 icontract 装饰器写入源码副本，绝不改动原文件。"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider

from .templates import ContractCandidate, FunctionContracts

DEFAULT_ALIAS = "_evominer_icontract"

__all__ = [
    "DEFAULT_ALIAS",
    "ContractInjectionError",
    "inject_source",
    "write_instrumented_copy",
]

_ALIAS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ContractInjectionError(ValueError):
    """目标函数不存在、别名冲突或试图覆盖源文件时抛出。"""


class _ContractInjector(cst.CSTTransformer):
    """按（函数名，def 行号）定位函数，并把缺失的契约装饰器放在最内层。"""

    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(
        self,
        targets: dict[tuple[str, int], tuple[ContractCandidate, ...]],
        alias: str,
    ) -> None:
        super().__init__()
        self._targets = targets
        self._alias = alias
        self._visited: set[tuple[str, int]] = set()
        self.applied = 0

    def leave_FunctionDef(
        self,
        original_node: cst.FunctionDef,
        updated_node: cst.FunctionDef,
    ) -> cst.FunctionDef:
        position = self.get_metadata(PositionProvider, original_node.name)
        key = (original_node.name.value, position.start.line)
        if key not in self._targets:
            return updated_node
        self._visited.add(key)

        code_helper = cst.Module(body=())
        existing = {
            code_helper.code_for_node(item.decorator).strip()
            for item in updated_node.decorators
        }
        added: list[cst.Decorator] = []
        for candidate in self._targets[key]:
            # render_decorator 返回 "@alias.kind(predicate)"，CST 装饰器节点不包含 @。
            expression_source = candidate.render_decorator(self._alias)[1:]
            expression = cst.parse_expression(expression_source)
            normalized = code_helper.code_for_node(expression).strip()
            if normalized in existing:
                continue
            existing.add(normalized)
            added.append(cst.Decorator(decorator=expression))

        if not added:
            return updated_node
        self.applied += len(added)
        # 追加在原有装饰器之后，让契约最靠近原函数；这样 @classmethod、
        # @staticmethod、@property 等仍位于外层，icontract 看到的是普通函数。
        return updated_node.with_changes(
            decorators=tuple(updated_node.decorators) + tuple(added)
        )

    def missing_targets(self) -> set[tuple[str, int]]:
        return set(self._targets) - self._visited


def _group_targets(
    function_contracts: Iterable[FunctionContracts],
) -> dict[tuple[str, int], tuple[ContractCandidate, ...]]:
    """合并同一函数的候选列表，保持调用方给出的顺序并去掉重复谓词。"""
    grouped: dict[tuple[str, int], list[ContractCandidate]] = {}
    for block in function_contracts:
        if not isinstance(block, FunctionContracts):
            raise TypeError("function_contracts 的元素必须是 FunctionContracts")
        if not _ALIAS_RE.fullmatch(block.func_name):
            raise ContractInjectionError(f"非法函数名：{block.func_name!r}")
        if block.lineno <= 0:
            raise ContractInjectionError(f"{block.func_name} 的行号必须为正整数")
        key = (block.func_name, block.lineno)
        bucket = grouped.setdefault(key, [])
        seen = {(item.kind, item.predicate) for item in bucket}
        for candidate in block.contracts:
            marker = (candidate.kind, candidate.predicate)
            if marker not in seen:
                seen.add(marker)
                bucket.append(candidate)
    return {key: tuple(value) for key, value in grouped.items()}


def _has_contract_import(module: cst.Module, alias: str) -> bool:
    """检查模块顶层是否已有目标别名，并拒绝把同一别名绑定给其他对象。"""
    for statement in module.body:
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        for small in statement.body:
            if not isinstance(small, cst.Import):
                continue
            for imported in small.names:
                bound = imported.evaluated_alias or imported.evaluated_name.split(".", 1)[0]
                if bound != alias:
                    continue
                if imported.evaluated_name == "icontract" and imported.evaluated_alias == alias:
                    return True
                raise ContractInjectionError(
                    f"模块已把 {alias!r} 绑定给 {imported.evaluated_name!r}，请换一个别名"
                )
    return False


def _is_docstring_statement(statement: cst.BaseStatement) -> bool:
    return (
        isinstance(statement, cst.SimpleStatementLine)
        and len(statement.body) == 1
        and isinstance(statement.body[0], cst.Expr)
        and isinstance(statement.body[0].value, (cst.SimpleString, cst.ConcatenatedString))
    )


def _is_future_import(statement: cst.BaseStatement) -> bool:
    if not isinstance(statement, cst.SimpleStatementLine):
        return False
    return all(
        isinstance(small, cst.ImportFrom)
        and not small.relative
        and isinstance(small.module, cst.Name)
        and small.module.value == "__future__"
        for small in statement.body
    )


def _ensure_import(module: cst.Module, alias: str) -> cst.Module:
    """在模块 docstring 与 future imports 之后插入 icontract 导入。"""
    if _has_contract_import(module, alias):
        return module
    body = list(module.body)
    index = 0
    if body and _is_docstring_statement(body[0]):
        index = 1
    while index < len(body) and _is_future_import(body[index]):
        index += 1
    import_statement = cst.parse_statement(f"import icontract as {alias}\n")
    return module.with_changes(body=tuple(body[:index]) + (import_statement,) + tuple(body[index:]))


def _transform_module(
    module: cst.Module,
    function_contracts: Iterable[FunctionContracts],
    alias: str,
) -> tuple[cst.Module, int]:
    if not isinstance(alias, str) or not _ALIAS_RE.fullmatch(alias):
        raise ContractInjectionError(f"icontract 模块别名不是合法标识符：{alias!r}")
    targets = _group_targets(function_contracts)
    if not targets:
        return module, 0

    injector = _ContractInjector(targets, alias)
    wrapper = MetadataWrapper(module)
    try:
        updated = wrapper.visit(injector)
    except cst.ParserSyntaxError as exc:
        raise ContractInjectionError(f"libcst 无法解析源码：{exc}") from exc
    missing = injector.missing_targets()
    if missing:
        listed = "、".join(f"{name}@{line}" for name, line in sorted(missing, key=lambda x: (x[1], x[0])))
        raise ContractInjectionError(f"源码中找不到目标函数：{listed}")
    if injector.applied == 0:
        # 重复注入时保持输入字节/字符串完全不变，不额外插入一条无用导入。
        return module, 0
    return _ensure_import(updated, alias), injector.applied


def inject_source(
    source: str,
    function_contracts: Iterable[FunctionContracts],
    *,
    alias: str = DEFAULT_ALIAS,
) -> str:
    """返回注入契约后的新源码字符串；原字符串保持不变。

    ``function_contracts`` 精确定位到原始源码的函数定义行。对生成的源码重新
    提取契约后再次注入是幂等的：已经存在的相同装饰器不会再次插入。目标不
    存在或别名冲突时抛
    :class:`ContractInjectionError`，不会产生只注入了一半的结果。
    """
    try:
        module = cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        raise ContractInjectionError(f"libcst 无法解析源码：{exc}") from exc
    updated, applied = _transform_module(module, function_contracts, alias)
    return source if applied == 0 else updated.code


def write_instrumented_copy(
    source_path: str | os.PathLike[str],
    destination_path: str | os.PathLike[str],
    function_contracts: Iterable[FunctionContracts],
    *,
    alias: str = DEFAULT_ALIAS,
) -> Path:
    """读取原文件，只把注入后的结果写到另一个路径，并返回该路径。

    调用方通常把 ``destination_path`` 放在 ``contracts_out/`` 下。若目标与源
    指向同一文件（含已存在的硬链接）会拒绝写入，从接口层保证原仓库不被修改。
    """
    source = Path(source_path)
    destination = Path(destination_path)
    source_resolved = source.resolve(strict=True)
    destination_resolved = destination.resolve(strict=False)
    same_file = source_resolved == destination_resolved
    if destination.exists():
        try:
            same_file = same_file or os.path.samefile(source, destination)
        except OSError:
            pass
    if same_file:
        raise ContractInjectionError("目标路径与原文件相同；契约注入只能写入源码副本")

    raw = source.read_bytes()
    try:
        module = cst.parse_module(raw)
    except cst.ParserSyntaxError as exc:
        raise ContractInjectionError(f"libcst 无法解析 {source}：{exc}") from exc
    updated, applied = _transform_module(module, function_contracts, alias)
    output = raw if applied == 0 else updated.bytes
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(output)
    return destination
