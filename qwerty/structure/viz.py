"""M2 任务 4：lolviz 结构可视化（issue #6）。

把典型函数的 AST 与运行时数据结构（嵌套列表、字典）用 lolviz 画出来并导出
SVG 到 ``reports/figures/``，供报告第 4.2 节插图。

前置：系统必须有 graphviz 的 ``dot`` 可执行文件（``brew install graphviz``）
——lolviz 只能 import 成功，没有 dot 一渲染就抛
``ExecutableNotFound: failed to execute PosixPath('dot')``（分工方案 §7 坑 3）。
"""

from __future__ import annotations

import ast
import shutil
from pathlib import Path
from typing import Any

import lolviz

__all__ = [
    "DotNotAvailableError",
    "require_dot",
    "ast_to_nested",
    "ast_viz_source",
    "data_viz_source",
    "save_svg",
    "render_ast_svg",
    "render_data_svg",
]


class DotNotAvailableError(RuntimeError):
    """系统没有 graphviz 的 ``dot``，无法把 lolviz 的 Graphviz 源渲染成 SVG。"""


def require_dot() -> str:
    """确认系统 ``dot`` 可用并返回其路径，否则给出可操作的报错。"""
    dot = shutil.which("dot")
    if dot is None:
        raise DotNotAvailableError(
            "找不到 graphviz 的 dot 可执行文件——lolviz 渲染的硬前置。"
            "安装方式：macOS `brew install graphviz`，"
            "Ubuntu/Debian `sudo apt install graphviz`，"
            "Windows 用官方安装包并勾选 Add to PATH。"
        )
    return dot


def ast_to_nested(node: ast.AST) -> dict[str, Any]:
    """把 ``ast`` 节点转成 lolviz.objviz 可画的嵌套 dict/list 结构。

    - 节点名放在 ``node`` 键；字段名保留
    - 跳过 ``ctx`` 与 ``type_comment``（ast.Load/Store 之类的实现噪声）
    - 常量保留原值；其他非 AST 值降级为 ``repr`` 字符串
    """
    if not isinstance(node, ast.AST):
        raise TypeError(f"ast_to_nested 需要 ast.AST，拿到 {type(node).__name__}")

    out: dict[str, Any] = {"node": type(node).__name__}
    for field, value in ast.iter_fields(node):
        if field in ("ctx", "type_comment"):
            continue
        out[field] = _nested_value(value)
    return out


def _nested_value(value: Any) -> Any:
    if isinstance(value, ast.AST):
        return ast_to_nested(value)
    if isinstance(value, list):
        return [_nested_value(v) for v in value]
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return repr(value)


def ast_viz_source(source: str) -> Any:
    """对源码文本返回 lolviz 的 AST 可视化 Graphviz Source。"""
    tree = ast.parse(source)
    return lolviz.objviz(ast_to_nested(tree))


def data_viz_source(data: Any) -> Any:
    """对任意运行时数据结构（嵌套 list/dict 等）返回 Graphviz Source。"""
    return lolviz.objviz(data)


def save_svg(source: Any, out_path: str | Path) -> Path:
    """把 lolviz 返回的 Graphviz ``Source`` 渲染成 SVG 写入 ``out_path``。"""
    require_dot()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    svg = source.pipe(format="svg")
    if isinstance(svg, bytes):
        out.write_bytes(svg)
    else:
        out.write_text(svg, encoding="utf-8")
    return out


def render_ast_svg(source: str, out_path: str | Path) -> Path:
    """渲染源码的 AST 并写成 SVG 文件，返回写出的路径。"""
    return save_svg(ast_viz_source(source), out_path)


def render_data_svg(data: Any, out_path: str | Path) -> Path:
    """渲染运行时数据结构并写成 SVG 文件，返回写出的路径。"""
    return save_svg(data_viz_source(data), out_path)
