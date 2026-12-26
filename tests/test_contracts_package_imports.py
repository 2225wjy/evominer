"""#46：src 布局包内相对导入的注入、求解、最小化与稳定去重。"""

from __future__ import annotations

import ast
from pathlib import Path

import icontract
import pytest

from evominer.contracts import (
    PackageContext,
    hunt,
    package_context,
)
from evominer.store import EvidenceStore
from evominer.types import CandidateFunction


def test_package_context_for_src_layout_nested_packages_init_and_plain_module(tmp_path: Path):
    root = tmp_path / "repo"
    pkg = root / "src" / "demo_pkg"
    nested = pkg / "sub"
    nested.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (nested / "__init__.py").write_text("", encoding="utf-8")
    module = nested / "mod.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    plain = root / "plain.py"
    plain.write_text("VALUE = 1\n", encoding="utf-8")

    context = package_context(module)
    assert context == PackageContext(
        import_root=(root / "src").resolve(),
        top_package="demo_pkg",
        module_name="demo_pkg.sub.mod",
    )
    package_init = package_context(pkg / "__init__.py")
    assert package_init is not None
    assert package_init.module_name == "demo_pkg"
    assert package_init.import_root == (root / "src").resolve()
    assert package_context(plain) is None


def _package_fixture_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    package = repo / "src" / "demo_pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('"""测试包。"""\n', encoding="utf-8")
    (package / "helper.py").write_text(
        'def label_for(flag: bool):\n    return "ok" if flag else 0\n',
        encoding="utf-8",
    )
    lexer = package / "lexer.py"
    source = (
        "from .helper import label_for\n\n"
        "def status_label(flag: bool) -> str:\n"
        "    return label_for(flag)\n"
    )
    lexer.write_text(source, encoding="utf-8")
    return repo, lexer, source


def test_src_layout_relative_import_runs_real_pipeline_and_package_script_reproduces(tmp_path: Path):
    repo, lexer, source = _package_fixture_repo(tmp_path)
    original_bytes = {
        path.relative_to(repo): path.read_bytes()
        for path in (lexer, lexer.parent / "helper.py", lexer.parent / "__init__.py")
    }
    function_line = next(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "status_label"
    )
    project = "acme/package"
    output = tmp_path / "contracts_out"
    with EvidenceStore(tmp_path / "q.db") as store:
        store.candidate_functions(
            [
                CandidateFunction(
                    project=project,
                    path="src/demo_pkg/lexer.py",
                    func_name="status_label",
                    lineno=function_line,
                    cyclomatic=1,
                    max_depth=0,
                    has_type_hints=True,
                    pattern_hits=(),
                    executed_at_runtime=True,
                    score=10.0,
                )
            ]
        )
        first = hunt(
            store,
            project,
            repo,
            run_id="package-run-1",
            output_root=output,
            timeout_seconds=45.0,
            per_condition_timeout=10.0,
            minimization_timeout_seconds=15.0,
        )
        if first.outcomes and first.outcomes[0].status == "execution_error":
            detail = first.outcomes[0].detail.casefold()
            if any(
                marker in detail
                for marker in ("dll load failed", "libz3.dll", "no module named crosshair")
            ):
                pytest.skip("本机无法加载 crosshair/z3 原生扩展；相对导入全链路由 Linux CI 验证")
        assert [item.status for item in first.outcomes] == ["saved"], first.outcomes
        assert first.outcomes[0].detail == (
            "满足前置条件的调用违反声明式返回值契约："
            "type_annotation/ensure 契约 'lambda result: isinstance(result, str)'"
            "（-> str）；类型提示也可能滞后于实现，建议人工复核。"
        )
        [finding] = store.findings("package-run-1")
        assert (finding.func_name, finding.verdict, finding.confidence) == (
            "status_label",
            "real_bug",
            "medium",
        )
        lines = finding.counterexample.splitlines()
        assert len(lines) == 5
        assert lines[0].startswith("# evominer-module-sha256: ")
        assert lines[1] == "import importlib, sys"
        assert "sys.path.insert(0, " in lines[2]
        assert lines[3].endswith("import_module('demo_pkg.lexer'))")
        assert lines[4] == "eval('status_label(False)', _namespace)"
        with pytest.raises(icontract.ViolationError):
            exec(compile(finding.counterexample, "<package-repro>", "exec"), {})

        copied_helpers = list(
            (output / "acme__package" / "candidates").glob("*/src/demo_pkg/helper.py")
        )
        assert len(copied_helpers) == 1
        assert copied_helpers[0].is_file()
        assert not (lexer.parent / "__pycache__").exists()

        # 不同输出根目录会产生不同的脚本路径，但按模块摘要+最小调用仍能跨 run_id 去重。
        second = hunt(
            store,
            project,
            repo,
            run_id="package-run-2",
            output_root=tmp_path / "contracts_out_other",
            timeout_seconds=45.0,
            per_condition_timeout=10.0,
            minimization_timeout_seconds=15.0,
        )
        assert second.saved_count == 0
        assert [item.status for item in second.outcomes] == ["duplicate"]
        assert len(store.findings()) == 1

    for relative, expected in original_bytes.items():
        assert (repo / relative).read_bytes() == expected
