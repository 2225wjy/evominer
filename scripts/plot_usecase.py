"""生成报告第 2 章用例图（纯 SVG，无外部依赖）。

用法：``python scripts/plot_usecase.py``，输出 ``reports/figures/use_case.svg``。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "figures" / "use_case.svg"

WIDTH, HEIGHT = 1040, 640
USECASES = [
    ("UC-1", "演化挖掘", "M1：commits / issues / metrics", 180),
    ("UC-2", "候选定位", "M2：AST/CST 打分与动态验证", 250),
    ("UC-3", "契约 hunt", "M3：注入 → crosshair → verdict", 320),
    ("UC-4", "质量门禁", "M4：pytest + coverage ≥ 80%", 390),
    ("UC-5", "实证分析", "M4：notebook 取数 + 关系代数", 460),
    ("UC-6", "报告统稿", "M4：章节合并、图表编号与导出", 530),
]


def _actor(x: int, y: int, name: str) -> list[str]:
    return [
        f'<circle cx="{x}" cy="{y - 46}" r="14" fill="none" stroke="#1f2937" stroke-width="2"/>',
        f'<line x1="{x}" y1="{y - 32}" x2="{x}" y2="{y}" stroke="#1f2937" stroke-width="2"/>',
        f'<line x1="{x - 24}" y1="{y - 20}" x2="{x + 24}" y2="{y - 20}" stroke="#1f2937" stroke-width="2"/>',
        f'<line x1="{x}" y1="{y}" x2="{x - 20}" y2="{y + 28}" stroke="#1f2937" stroke-width="2"/>',
        f'<line x1="{x}" y1="{y}" x2="{x + 20}" y2="{y + 28}" stroke="#1f2937" stroke-width="2"/>',
        f'<text x="{x}" y="{y + 50}" text-anchor="middle" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="14" fill="#111827">{name}</text>',
    ]


def build_svg() -> str:
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">',
        f'<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="520" y="34" text-anchor="middle" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="18" font-weight="bold" fill="#111827">EvoMiner 系统用例图</text>',
        '<rect x="250" y="70" width="540" height="520" rx="10" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="6 4"/>',
        '<text x="520" y="94" text-anchor="middle" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="13" fill="#475569">EvoMiner 平台边界</text>',
    ]

    # Actors
    parts += _actor(90, 220, "研究者 / 平台开发者")
    parts += _actor(950, 260, "目标项目维护者")
    parts += _actor(950, 430, "课程验收（组长 / 助教）")

    # Use cases
    for code, title, desc, cy in USECASES:
        parts += [
            f'<ellipse cx="520" cy="{cy}" rx="190" ry="30" fill="#eff6ff" stroke="#3b82f6" stroke-width="1.5"/>',
            f'<text x="520" y="{cy - 5}" text-anchor="middle" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="14" font-weight="bold" fill="#1e3a8a">{code} {title}</text>',
            f'<text x="520" y="{cy + 14}" text-anchor="middle" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="11" fill="#475569">{desc}</text>',
        ]

    # Links: researcher -> UC1..UC6, maintainer -> UC3, acceptance -> UC4/UC5/UC6
    for _, _, _, cy in USECASES:
        parts.append(
            f'<line x1="128" y1="205" x2="330" y2="{cy}" stroke="#64748b" stroke-width="1.2"/>'
        )
    parts += [
        '<line x1="912" y1="245" x2="710" y2="320" stroke="#64748b" stroke-width="1.2"/>',
        '<text x="800" y="272" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="11" fill="#475569">审计 finding</text>',
        '<line x1="912" y1="415" x2="710" y2="392" stroke="#64748b" stroke-width="1.2"/>',
        '<line x1="912" y1="430" x2="710" y2="460" stroke="#64748b" stroke-width="1.2"/>',
        '<line x1="912" y1="445" x2="710" y2="530" stroke="#64748b" stroke-width="1.2"/>',
        '<text x="800" y="480" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="11" fill="#475569">核查 issue / PR / CI</text>',
    ]

    # Include / dependency arrows between UC1->UC2->UC3->UC5->UC6
    for y1, y2 in [(210, 220), (280, 290), (350, 430), (490, 500)]:
        parts.append(
            f'<line x1="520" y1="{y1}" x2="520" y2="{y2}" stroke="#0f766e" stroke-width="1.5" marker-end="url(#arrow)"/>'
        )
    parts += [
        '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#0f766e"/></marker></defs>',
        '<text x="540" y="565" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="11" fill="#0f766e">依赖：前一级产物经存证库 data/evidence.db 流入下一级</text>',
        "</svg>",
    ]
    return "\n".join(parts) + "\n"


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build_svg(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
