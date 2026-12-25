"""viz.py 测试（issue #6）：AST 结构化 → lolviz → SVG。"""

import ast
import os
import shutil

import pytest

from evominer.structure.viz import (
    DotNotAvailableError,
    ast_to_nested,
    ast_viz_source,
    data_viz_source,
    render_ast_svg,
    render_data_svg,
    require_dot,
    save_svg,
)

# CI 的 ci.yml 已显式安装 graphviz；若 CI 上 dot 缺失必须让用例失败而不是 skip，
# 否则绿灯通过但 viz 覆盖率静默掉下去（PR #30 评审意见）。
_skip_without_dot = shutil.which("dot") is None and not os.environ.get("CI")
needs_dot = pytest.mark.skipif(_skip_without_dot, reason="系统未安装 graphviz 的 dot")


def test_ast_to_nested_keeps_structure_and_skips_ctx():
    tree = ast.parse("def add(a, b):\n    return a + b\n")
    nested = ast_to_nested(tree)
    assert nested["node"] == "Module"
    fn = nested["body"][0]
    assert fn["node"] == "FunctionDef"
    assert fn["name"] == "add"
    # ast.Load 之类的 ctx 噪声被剔除
    assert "ctx" not in fn["args"]["args"][0]
    # Add 节点的 left/right 是 Name
    ret = fn["body"][0]["value"]
    assert ret["node"] == "BinOp"
    assert ret["op"]["node"] == "Add"
    assert ret["left"]["node"] == "Name"
    assert ret["left"]["id"] == "a"


def test_ast_to_nested_rejects_non_ast():
    with pytest.raises(TypeError):
        ast_to_nested("not an ast")


def test_ast_to_nested_handles_non_ast_values_by_repr():
    tree = ast.parse("x = 123\n")
    nested = ast_to_nested(tree)
    assign = nested["body"][0]
    assert assign["node"] == "Assign"
    assert assign["value"]["node"] == "Constant"
    assert assign["value"]["value"] == 123


def test_ast_viz_source_returns_graphviz_source():
    src = ast_viz_source("def f(x):\n    return x\n")
    assert hasattr(src, "source")
    # objviz 生成的 DOT 里应有 Func 相关节点
    assert "FunctionDef" in src.source
    assert "digraph" in src.source


def test_data_viz_source_returns_graphviz_source():
    data = {"a": [1, 2], "b": {"nested": [3]}}
    src = data_viz_source(data)
    assert hasattr(src, "source")
    assert "digraph" in src.source


def test_require_dot_raises_actionable_error(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(DotNotAvailableError) as exc:
        require_dot()
    assert "graphviz" in str(exc.value)


@needs_dot
def test_render_ast_svg_writes_valid_svg(tmp_path):
    out = render_ast_svg("def add(a, b):\n    return a + b\n", tmp_path / "ast.svg")
    text = out.read_text(encoding="utf-8")
    assert "<svg" in text
    assert out.stat().st_size > 200


@needs_dot
def test_render_data_svg_writes_valid_svg(tmp_path):
    out = render_data_svg([[1, 2], {"k": [3, 4]}], tmp_path / "data.svg")
    text = out.read_text(encoding="utf-8")
    assert "<svg" in text
    assert out.stat().st_size > 200


@needs_dot
def test_save_svg_creates_parent_dir(tmp_path):
    src = data_viz_source([1, 2, 3])
    out = save_svg(src, tmp_path / "deep" / "dir" / "x.svg")
    assert out.exists()
