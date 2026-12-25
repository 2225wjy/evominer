#!/usr/bin/env python3
"""生成报告 §3.1 的四子系统数据流图：reports/figures/architecture_dataflow.svg。

用法：
    python scripts/plot_architecture.py
依赖：系统 graphviz 的 dot（与 M2 lolviz 图相同的前置）。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "figures" / "architecture_dataflow.svg"

DOT = r'''digraph G {
  rankdir=LR;
  fontname="Helvetica";
  node [fontname="Helvetica", fontsize=11, shape=box, style="rounded,filled",
        fillcolor="#f5f7fb", color="#8a94a6"];
  edge [fontname="Helvetica", fontsize=9, color="#5b6b82"];

  project [label="目标项目 git 历史\nflask · jinja · requests",
           shape=box3d, fillcolor="#eef2f7"];

  subgraph cluster_pipeline {
    label="四子系统流水线";
    labeljust=l;
    fontsize=11;
    color="#c4ccd9";
    style="rounded,dashed";

    m1 [label="M1 演化挖掘\nGitPython · requests · bs4", fillcolor="#fff4e0"];
    m2 [label="M2 程序结构分析\nast · libcst · lolviz · pysnooper", fillcolor="#e6f4ea"];
    m3 [label="M3 契约与符号执行\nicontract · crosshair · z3", fillcolor="#e8f0fe"];
    m4 [label="M4 质量保障与实证\ncoverage · coddpiece · pytest · jupyter",
        fillcolor="#f3e8fd"];
  }

  db [label="存证库 data/qwerty.db\ncommit_fact · commit_file · issue\ncandidate_function · qwerty_finding · analysis_run",
      shape=cylinder, fillcolor="#eef2f7"];

  project -> m1 [label=" git log / issue API"];
  m1 -> m2 [label=" hotspots()\n当前路径 → churn"];
  m2 -> m3 [label=" candidate_function\n按 score 降序"];
  m3 -> m4 [label=" qwerty_finding"];

  m1 -> db [label=" commit_fact / commit_file / issue"];
  m2 -> db [label=" candidate_function"];
  m3 -> db [label=" qwerty_finding"];
  db -> m4 [label=" 全表读 + coverage / analysis_run", style=bold];
  m4 -> db [label=" analysis_run / coverage_pct", style=dashed];
}
'''


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["dot", "-Tsvg", "-o", str(OUT)],
        input=DOT, text=True, check=True,
    )
    print(f"written {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
