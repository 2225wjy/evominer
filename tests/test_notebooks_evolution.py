"""notebooks/01_evolution.ipynb 离线执行回归：有数据出图且与 metrics 一致，空库不报错。"""

from __future__ import annotations

from pathlib import Path

import nbformat
from nbclient import NotebookClient

from evominer.store import EvidenceStore

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "01_evolution.ipynb"
FIGURES = (
    "bugfix_ratio.svg",
    "churn_top_files.svg",
    "repair_interval_hist.svg",
    "author_module_coupling.svg",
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
    base = 1767225600  # 2026-01-01T00:00:00Z
    day = 86400
    commits = [
        ("s1", "acme/evolve", "alice", base, "add module", 0, 0, 0, 10, 2, 0),
        ("s2", "acme/evolve", "alice", base + 5 * day, "fix crash", 1, 0, 1, 6, 4, 1),
        ("s3", "acme/evolve", "bob", base + 10 * day, "address edge bug", 1, 0, 1, 3, 3, 0),
        ("s4", "acme/evolve", "bob", base + 12 * day, "merge branch", 0, 1, 2, 50, 50, 0),
    ]
    files = [
        ("s1", "acme/evolve", "pkg/evolve.py", 10, 2, None),
        ("s2", "acme/evolve", "pkg/evolve.py", 6, 4, None),
        ("s3", "acme/evolve", "pkg/evolve.py", 3, 3, None),
        ("s4", "acme/evolve", "pkg/evolve.py", 50, 50, None),
    ]
    issues = [
        ("acme/evolve", 1, "Crash on empty", "closed", 1, base, base + 2 * day, 7),
        ("acme/evolve", 2, "Open bug", "open", 1, base + 3 * day, None, None),
    ]
    with EvidenceStore(db_path) as store:
        with store.conn:
            store.conn.executemany(
                "INSERT INTO commit_fact (sha, project, author, ts, ts_iso, message, "
                "is_bugfix, is_merge, parent_count, added, deleted, bugfix_strong, bugfix_rules) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (sha, proj, author, ts, "2026-01-01T00:00:00+00:00", msg,
                     bugfix, merge, parents, added, deleted, strong, "[]")
                    for (sha, proj, author, ts, msg, bugfix, merge, parents, added, deleted, strong) in commits
                ],
            )
            store.conn.executemany(
                "INSERT INTO commit_file (sha, project, path, added, deleted, renamed_from) "
                "VALUES (?,?,?,?,?,?)",
                files,
            )
            store.conn.executemany(
                "INSERT INTO issue (project, issue_no, title, state, is_bug, opened_at, "
                "closed_at, labels, body, closing_pr, body_langs) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (proj, no, title, state, is_bug, opened, closed, "[]", "", closing_pr, None)
                    for (proj, no, title, state, is_bug, opened, closed, closing_pr) in issues
                ],
            )


def test_notebook_01_renders_figures_and_matches_metrics(monkeypatch, tmp_path: Path):
    db = tmp_path / "seeded.db"
    _seed_db(db)
    notebook = _execute(monkeypatch, tmp_path, db)
    streams, htmls = _outputs(notebook)
    assert "acme/evolve" in htmls and "pkg/evolve.py" in htmls
    assert "66.7%" in htmls and "33.3%" in htmls
    assert "全部一致： True" in streams
    fig_dir = tmp_path / "figures"
    for name in FIGURES:
        svg = (fig_dir / name).read_text(encoding="utf-8")
        assert "<svg" in svg and "暂无数据" not in svg


def test_notebook_01_handles_empty_database(monkeypatch, tmp_path: Path):
    db = tmp_path / "empty.db"
    EvidenceStore(db).close()
    notebook = _execute(monkeypatch, tmp_path, db)
    streams, _ = _outputs(notebook)
    assert "空结果" in streams
    fig_dir = tmp_path / "figures"
    for name in FIGURES:
        assert "暂无数据" in (fig_dir / name).read_text(encoding="utf-8")
