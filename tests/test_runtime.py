"""runtime.py 测试（issue #7）：pysnooper 动态追踪 → 写回 CandidateFunction。"""

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evominer.store import EvidenceStore
from evominer.structure.ranking import rank
from evominer.structure.runtime import (
    TraceResult,
    apply_trace,
    execution_stats,
    functions_executed,
    trace_callable,
    trace_pytest,
)
from evominer.types import CommitFact


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def project(tmp_path):
    """一个最小的项目目录：pkg/calc.py + tests/test_calc.py。"""
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "calc.py").write_text(
        "def helper(x):\n"
        "    return x + 1\n"
        "\n"
        "def untouched(x):\n"
        "    return x - 1\n"
        "\n"
        "def target(a):\n"
        "    return helper(a) * 2\n",
        encoding="utf-8",
    )
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        "from pkg.calc import target\n"
        "\n"
        "def test_target():\n"
        "    assert target(3) == 8\n",
        encoding="utf-8",
    )
    return root


def _commit(sha: str, project_name: str, path: str, added: int = 10) -> CommitFact:
    return CommitFact(
        sha=sha, project=project_name, author="dev <d@e>",
        ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
        message="Fix bug", is_bugfix=True, added=added, deleted=0,
        files=((path, added, 0),),
    )


# ---------- trace_callable ----------

def test_snoop_sink_parses_source_paths_and_call_events():
    from evominer.structure.runtime import _SnoopSink

    sink = _SnoopSink()
    sink.write(
        "Source path:... /repo/pkg/a.py\n"
        "23:26:45.605659 call         4 def target(a):\n"
        "23:26:45.605719 line         5     return helper(a) * 2\n"
        "    Source path:... <frozen importlib>\n"
        "    23:26:45.605730 call       934 SOURCE IS UNAVAILABLE\n"
        "Source path:... pkg/a.py\n"
        "23:26:45.605738 line        12     return x + 1\n"
    )
    res = sink.result(exit_code=0)
    assert res.exit_code == 0
    assert ("/repo/pkg/a.py", 4) in res.called_lines
    assert ("/repo/pkg/a.py", 4) in res.executed_lines
    assert ("pkg/a.py", 12) in res.executed_lines
    assert all(not p.startswith("<") for p, _ in res.executed_lines)


def test_trace_callable_records_executed_lines_and_skips_untouched(project):
    mod = _load_module(project / "pkg" / "calc.py", "runtime_test_calc_a")
    res = trace_callable(mod.target, 3, depth=5)
    assert isinstance(res, TraceResult)
    assert res.executed_lines
    paths = {Path(p).resolve() for p, _ in res.executed_lines}
    assert (project / "pkg" / "calc.py").resolve() in paths
    executed_in_calc = {ln for p, ln in res.executed_lines if Path(p).name == "calc.py"}
    # helper 被 target 调用 → 命中；untouched 没被调用 → 不命中
    helper, untouched, target = mod.helper, mod.untouched, mod.target
    assert any(ln >= helper.__code__.co_firstlineno for ln in executed_in_calc)
    assert not any(
        untouched.__code__.co_firstlineno <= ln < target.__code__.co_firstlineno
        for ln in executed_in_calc
    )


# ---------- functions_executed ----------

def test_functions_executed_maps_lines_to_functions(project):
    mod = _load_module(project / "pkg" / "calc.py", "runtime_test_calc_b")
    calc = (project / "pkg" / "calc.py").resolve()
    h = mod.helper.__code__.co_firstlineno
    u = mod.untouched.__code__.co_firstlineno
    t = mod.target.__code__.co_firstlineno

    # 只给 helper、target 内的行号：helper 行 2、target 行 8
    trace = TraceResult(executed_lines=frozenset({
        (str(calc), h + 1),
        (str(calc), t + 1),
    }))
    got = functions_executed(project, trace)
    assert got == {("pkg/calc.py", h), ("pkg/calc.py", t)}
    assert ("pkg/calc.py", u) not in got


def test_functions_executed_ignores_outside_and_test_files(project):
    calc = (project / "pkg" / "calc.py").resolve()
    test_file = (project / "tests" / "test_calc.py").resolve()
    trace = TraceResult(executed_lines=frozenset({
        ("/usr/lib/python3.11/json/decoder.py", 5),
        (str(test_file), 5),
        (str(calc), 2),
    }))
    got = functions_executed(project, trace)
    assert all(path == "pkg/calc.py" for path, _ in got)
    assert got


# ---------- apply_trace + 闭环 ----------

def test_apply_trace_writes_back_and_rescores(project):
    with EvidenceStore(project.parent / "evidence.db") as store:
        store.commit_facts([_commit("a" * 40, "acme/calc", "pkg/calc.py", 100)])
        before = rank(store, "acme/calc", project)
        assert before and all(r.executed_at_runtime is False for r in before)

        mod = _load_module(project / "pkg" / "calc.py", "runtime_test_calc_c")
        trace = trace_callable(mod.target, 3, depth=5)
        after = apply_trace(store, "acme/calc", project, trace)

        by_name = {r.func_name: r for r in after}
        assert by_name["target"].executed_at_runtime is True
        assert by_name["helper"].executed_at_runtime is True
        assert by_name["untouched"].executed_at_runtime is False

        # 被执行的函数拿 1.0 因子（相对未执行的 0.5 是 2 倍）
        before_by_name = {r.func_name: r for r in before}
        assert by_name["target"].score == pytest.approx(
            before_by_name["target"].score * 2, abs=0.02
        )
        assert by_name["untouched"].score == pytest.approx(
            before_by_name["untouched"].score
        )

        # 写回库：metrics_json 里的 executed_at_runtime 跟着变
        rows = {
            r["func_name"]: json.loads(r["metrics_json"])
            for r in store.conn.execute(
                "SELECT func_name, metrics_json FROM candidate_function WHERE project = ?",
                ("acme/calc",),
            )
        }
        assert rows["target"]["executed_at_runtime"] is True
        assert rows["untouched"]["executed_at_runtime"] is False


# ---------- execution_stats ----------

def test_execution_stats_reports_touch_rate(project):
    with EvidenceStore(project.parent / "evidence.db") as store:
        store.commit_facts([_commit("b" * 40, "acme/calc", "pkg/calc.py", 10)])
        # 初始全未执行
        rank(store, "acme/calc", project)
        stats = execution_stats(store, "acme/calc")
        assert stats["total"] == 3
        assert stats["executed"] == 0
        assert stats["rate"] == 0.0

        mod = _load_module(project / "pkg" / "calc.py", "runtime_test_calc_d")
        trace = trace_callable(mod.target, 3, depth=5)
        apply_trace(store, "acme/calc", project, trace)
        stats2 = execution_stats(store, "acme/calc")
        assert stats2["total"] == 3
        assert stats2["executed"] == 2
        assert stats2["rate"] == pytest.approx(2 / 3, abs=0.001)


def test_execution_stats_surfaces_corrupt_metrics_json(project):
    """损坏的 metrics_json 要直接报错，不能静默返回 rate=0.0（PR #29 评审意见）。"""
    with EvidenceStore(project.parent / "evidence.db") as store:
        store.commit_facts([_commit("c" * 40, "acme/calc", "pkg/calc.py", 10)])
        rank(store, "acme/calc", project)
        store.conn.execute("UPDATE candidate_function SET metrics_json = ?", ("{broken",))
        store.conn.commit()
        with pytest.raises(json.JSONDecodeError):
            execution_stats(store, "acme/calc")


# ---------- trace_pytest（集成，较慢） ----------

def test_trace_pytest_runs_suite_and_captures_functions(project):
    res = trace_pytest(project, depth=60)
    assert res.exit_code == 0
    got = functions_executed(project, res)
    names_linenos = {ln for path, ln in got if path == "pkg/calc.py"}
    assert names_linenos, "pytest 跑完后应至少追踪到一个生产函数"
    # 只跑了 target→helper，untouched 不该被追踪
    mod_text = (project / "pkg" / "calc.py").read_text(encoding="utf-8").splitlines()
    untouched_lineno = next(
        i + 1 for i, line in enumerate(mod_text) if line.startswith("def untouched")
    )
    assert ("pkg/calc.py", untouched_lineno) not in got


def test_trace_pytest_prefers_src_layout_package(tmp_path):
    """src 布局（包在 src/<pkg> 下）要被正确导入仓库源码而不是 site-packages。"""
    root = tmp_path / "srcproj"
    (root / "src" / "srclayoutdemo").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "srclayoutdemo" / "__init__.py").write_text(
        "def double(x):\n    return x * 2\n", encoding="utf-8")
    (root / "tests" / "test_demo.py").write_text(
        "from srclayoutdemo import double\n\n\ndef test_double():\n    assert double(2) == 4\n",
        encoding="utf-8",
    )
    res = trace_pytest(root, depth=60)
    assert res.exit_code == 0
    got = functions_executed(root, res)
    assert ("src/srclayoutdemo/__init__.py", 1) in got
