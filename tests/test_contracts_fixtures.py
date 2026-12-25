"""#16 确定性已知缺陷夹具：清单、真实 crosshair 全链路与报告渲染。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evominer.contracts import (
    BenchmarkReport,
    FixtureCheck,
    load_fixture_specs,
    render_markdown,
    run_fixture_suite,
)
from evominer.contracts.benchmarks import _FIXTURE_DIR


def test_manifest_declares_three_distinct_categories_and_existing_modules():
    specs = load_fixture_specs()
    assert len(specs) == 3
    assert [item.id for item in specs] == [
        "F1-boundary-index",
        "F2-return-contract",
        "F3-exception-semantics",
    ]
    assert {item.category for item in specs} == {
        "boundary",
        "return_contract",
        "exception_semantics",
    }
    assert all((_FIXTURE_DIR / item.module).is_file() for item in specs)
    assert all(item.verdict == "real_bug" for item in specs)
    assert {item.exception for item in specs} == {
        "IndexError",
        "ViolationError",
        "ZeroDivisionError",
    }
    assert {item.minimal_invocation for item in specs} == {
        "nth_item([], 0)",
        "status_label(False)",
        "decay_ratio(0, 1)",
    }
    assert all("不属于" not in item.defect and item.defect for item in specs)


def test_manifest_validation_rejects_bad_schema_missing_fields_and_duplicate_ids(tmp_path: Path):
    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text(json.dumps({"schema": 99, "fixtures": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema"):
        load_fixture_specs(bad_schema)

    missing = tmp_path / "missing.json"
    missing.write_text(
        json.dumps({"schema": 1, "fixtures": [{"id": "only-id"}]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="缺少字段"):
        load_fixture_specs(missing)

    original = json.loads((_FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))

    no_fixtures = tmp_path / "no_fixtures.json"
    no_fixtures.write_text(json.dumps({"schema": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="fixtures 必须是"):
        load_fixture_specs(no_fixtures)

    not_list = tmp_path / "not_list.json"
    not_list.write_text(json.dumps({"schema": 1, "fixtures": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="fixtures 必须是"):
        load_fixture_specs(not_list)

    bad_root = tmp_path / "bad_root.json"
    bad_root.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="根节点必须是对象"):
        load_fixture_specs(bad_root)

    invalid_json = tmp_path / "invalid.json"
    invalid_json.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="无法读取夹具清单"):
        load_fixture_specs(invalid_json)

    bad_verdict = json.loads(json.dumps(original))
    bad_verdict["fixtures"][0]["verdict"] = "probably_bug"
    bad_verdict_path = tmp_path / "bad_verdict.json"
    bad_verdict_path.write_text(json.dumps(bad_verdict), encoding="utf-8")
    with pytest.raises(ValueError, match="verdict"):
        load_fixture_specs(bad_verdict_path)

    bad_confidence = json.loads(json.dumps(original))
    bad_confidence["fixtures"][1]["confidence"] = "certain"
    bad_confidence_path = tmp_path / "bad_confidence.json"
    bad_confidence_path.write_text(json.dumps(bad_confidence), encoding="utf-8")
    with pytest.raises(ValueError, match="confidence"):
        load_fixture_specs(bad_confidence_path)

    original["fixtures"][1]["id"] = original["fixtures"][0]["id"]
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="id 必须唯一"):
        load_fixture_specs(duplicate)


@pytest.fixture(scope="module")
def real_report() -> BenchmarkReport:
    report = run_fixture_suite(timeout_seconds=45.0, per_condition_timeout=10.0)
    details = "\n".join(report.execution_error_details).casefold()
    if not report.all_passed and any(
        marker in details
        for marker in ("dll load failed", "libz3.dll", "no module named crosshair")
    ):
        pytest.skip("本机应用程序控制策略阻止 crosshair/z3 原生扩展；由 Linux CI 验证夹具")
    return report


def test_three_known_defects_pass_real_template_inject_solve_minimize_persist(real_report):
    assert real_report.all_passed, [
        (item.id, item.detail)
        for item in real_report.checks
        if not item.passed
    ]
    assert real_report.passed_count == len(real_report.checks) == 3
    assert [
        (
            item.id,
            item.observed_invocation,
            item.observed_exception,
            item.observed_verdict,
            item.observed_confidence,
        )
        for item in real_report.checks
    ] == [
        ("F1-boundary-index", "nth_item([], 0)", "IndexError", "real_bug", "medium"),
        ("F2-return-contract", "status_label(False)", "ViolationError", "real_bug", "medium"),
        ("F3-exception-semantics", "decay_ratio(0, 1)", "ZeroDivisionError", "real_bug", "medium"),
    ]
    assert all(item.expected_contract_src == item.observed_contract_src for item in real_report.checks)
    assert all(item.detail for item in real_report.checks)
    assert real_report.tool_versions["python"]
    assert real_report.tool_versions["icontract"] != "absent"
    assert real_report.tool_versions["crosshair-tool"] != "absent"


def test_report_serialization_and_markdown_are_honest_about_artificial_fixtures(real_report):
    payload = real_report.as_dict()
    assert payload["all_passed"] is True
    assert payload["passed_count"] == 3 and payload["total"] == 3
    assert len(payload["checks"]) == 3
    assert payload["checks"][0]["category"] == "boundary"

    markdown = render_markdown(real_report)
    assert "# M3 已知缺陷夹具回归" in markdown
    assert "人工构造" in markdown and "不属于真实开源项目缺陷" in markdown
    assert "`nth_item([], 0)`" in markdown
    assert "`status_label(False)`" in markdown
    assert "`decay_ratio(0, 1)`" in markdown
    assert "real_bug / medium" in markdown
    assert "3/3 通过" in markdown
    assert "evominer-fixture-suite-" not in markdown, "报告不应暴露临时绝对路径"


def test_failed_markdown_renders_missing_observed_values():
    check = FixtureCheck(
        id="F-failed",
        category="boundary",
        module="bad.py",
        function="f",
        passed=False,
        expected_invocation="f()",
        observed_invocation=None,
        expected_exception="ValueError",
        observed_exception=None,
        expected_verdict="real_bug",
        observed_verdict=None,
        expected_confidence="high",
        observed_confidence=None,
        expected_contract_src="@require(...)",
        observed_contract_src=None,
        detail="execution_error",
    )
    report = BenchmarkReport(checks=(check,), tool_versions={"python": "3.12"})
    assert not report.all_passed
    assert report.execution_error_details == ("execution_error",)
    markdown = render_markdown(report)
    assert "未产出" in markdown and "0/1 通过" in markdown
