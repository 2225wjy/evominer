"""notebooks/03_findings.ipynb 离线执行回归：有数据出图、无 finding 时空结果不报错。"""

from __future__ import annotations

from pathlib import Path

import nbformat
from nbclient import NotebookClient

from evominer.store import EvidenceStore
from evominer.types import CandidateFunction, Finding

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "03_findings.ipynb"
FIGURES = (
    "findings_by_verdict.svg",
    "churn_finding_density.svg",
    "finding_groups.svg",
)


def _execute(monkeypatch, tmp_path: Path, db_path: Path) -> nbformat.NotebookNode:
    fig_dir = tmp_path / "figures"
    monkeypatch.setenv("EVOMINER_DB", str(db_path))
    monkeypatch.setenv("EVOMINER_FIG_DIR", str(fig_dir))
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    NotebookClient(
        notebook,
        timeout=120,
        kernel_name="python3",
        resources={"metadata": {"path": str(ROOT)}},
    ).execute()
    return notebook


def _outputs(notebook: nbformat.NotebookNode) -> tuple[str, str]:
    streams: list[str] = []
    htmls: list[str] = []
    for cell in notebook.cells:
        if cell.cell_type != "code":
            continue
        for output in cell.get("outputs", []):
            assert output.get("output_type") != "error", output
            if output.get("output_type") == "stream":
                streams.append(str(output.get("text", "")))
            data = output.get("data", {})
            if "text/html" in data:
                htmls.append("".join(data["text/html"]))
    return "\n".join(streams), "\n".join(htmls)


def _seed_db(db_path: Path) -> None:
    with EvidenceStore(db_path) as store:
        with store.conn:
            store.conn.execute(
                "INSERT INTO commit_file (sha, project, path, added, deleted) VALUES (?,?,?,?,?)",
                ("s1", "acme/calc", "pkg/calc.py", 10, 2),
            )
            store.conn.execute(
                "INSERT INTO commit_fact (sha, project, author, ts, ts_iso, message, "
                "is_bugfix, is_merge, parent_count, added, deleted) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("s1", "acme/calc", "dev", 1, "2026-01-01T00:00:00+00:00", "add", 0, 0, 0, 10, 2),
            )
        store.candidate_functions(
            [
                CandidateFunction(
                    "acme/calc", "pkg/calc.py", "ratio", 10, 2, 1, True, (), False, 1.0
                )
            ]
        )
        store.add_finding(
            Finding(
                run_id="run-demo",
                project="acme/calc",
                func_name="ratio",
                contract_src="@_evominer_icontract.ensure(lambda result: result >= 0)",
                counterexample="# evominer-module-sha256: " + "a" * 64 + "\ndef __check__():\n    ratio(1, 0)\n",
                verdict="real_bug",
                confidence="high",
            )
        )
        store.start_run("run-demo", tool_versions={"crosshair-tool": "0.0.118"}, notes="acme/calc@abc1234")
        store.finish_run("run-demo", coverage_pct=96.0)


def test_notebook_03_renders_figures_from_database(monkeypatch, tmp_path: Path):
    db = tmp_path / "seeded.db"
    _seed_db(db)
    notebook = _execute(monkeypatch, tmp_path, db)
    streams, htmls = _outputs(notebook)
    assert "finding 总数: 1" in streams
    assert "acme/calc" in htmls and "real_bug" in htmls
    assert "run-demo" in htmls and "acme/calc@abc1234" in htmls
    fig_dir = tmp_path / "figures"
    for name in FIGURES:
        svg = (fig_dir / name).read_text(encoding="utf-8")
        assert "<svg" in svg and "暂无数据" not in svg


def test_notebook_03_handles_empty_database(monkeypatch, tmp_path: Path):
    db = tmp_path / "empty.db"
    EvidenceStore(db).close()
    notebook = _execute(monkeypatch, tmp_path, db)
    streams, _ = _outputs(notebook)
    assert "空结果" in streams
    fig_dir = tmp_path / "figures"
    for name in FIGURES:
        assert "暂无数据" in (fig_dir / name).read_text(encoding="utf-8")
