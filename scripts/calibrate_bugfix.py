#!/usr/bin/env python3
"""重新生成 reports/bugfix_calibration.txt —— 缺陷修复分类器的校准表。

这份表原先是手工跑出来的（2026-12-17），没有任何代码能复现它，导致它与
`python -m evominer.mining metrics` 的输出对不上（flask 宽松口径 443 vs 425）。
分类器在 0d9348c 之后改过，手写的那份就成了孤证。

本脚本只读存证库里已落库的 `bugfix_strong` / `bugfix_rules` 两列重新聚合，
不重新解析 commit message，因此结果与 `metrics` 子命令同源、必然一致。

用法：
    python scripts/calibrate_bugfix.py                    # 写 reports/bugfix_calibration.txt
    python scripts/calibrate_bugfix.py --db data/evidence.db --out /tmp/cal.txt
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

# metrics 子命令用的短名映射，保持两份报告的项目列一致
SHORT = {"pallets/flask": "flask", "psf/requests": "requests", "pallets/jinja": "jinja"}


def pct(part: int, whole: int) -> str:
    return f"{(part / whole * 100):.1f}%" if whole else "—"


def collect(db: Path) -> list[dict]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT project,
               COUNT(*)                                        AS total,
               SUM(is_bugfix)                                  AS loose,
               SUM(bugfix_strong)                              AS strong,
               SUM(is_bugfix AND NOT bugfix_strong)            AS weak_only
        FROM commit_fact
        WHERE is_merge = 0
        GROUP BY project
        """
    ).fetchall()
    out = []
    for r in rows:
        rules = Counter()
        for (raw,) in conn.execute(
            "SELECT bugfix_rules FROM commit_fact "
            "WHERE is_merge = 0 AND is_bugfix = 1 AND project = ? "
            "AND bugfix_rules IS NOT NULL AND bugfix_rules <> ''",
            (r["project"],),
        ):
            rules.update(name for name in raw.split(",") if name)
        out.append({
            "project": r["project"],
            "total": r["total"],
            "loose": r["loose"],
            "strong": r["strong"],
            "weak_only": r["weak_only"],
            "rules": rules,
        })
    conn.close()
    # 与 metrics 报告同样的项目顺序
    order = {v: i for i, v in enumerate(["flask", "requests", "jinja"])}
    out.sort(key=lambda d: order.get(SHORT.get(d["project"], ""), 99))
    return out


def render(stats: list[dict], db: Path) -> str:
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %z")
    lines = [
        f"分类器校准 —— 生成于 {now} · Python {sys.version.split()[0]}",
        f"数据源：{db}（commit_fact 表，is_merge=0）",
        "复现命令：python scripts/calibrate_bugfix.py",
        "",
        "本表由脚本从存证库聚合而来，与 `python -m evominer.mining metrics` 同源，",
        "两份报告的项目数字必然一致。口径定义：",
        "  宽松判定 = is_bugfix，命中任一规则（含裸 fix 弱规则）",
        "  严格判定 = bugfix_strong，仅命中强规则",
        "",
        f"{'项目':<10}{'非合并提交':>12}{'宽松判定':>10}{'占比':>9}"
        f"{'严格(仅强规则)':>16}{'占比':>9}{'仅弱规则':>10}",
    ]
    for s in stats:
        name = SHORT.get(s["project"], s["project"])
        lines.append(
            f"{name:<10}{s['total']:>12}{s['loose']:>10}"
            f"{pct(s['loose'], s['total']):>9}{s['strong']:>16}"
            f"{pct(s['strong'], s['total']):>9}{s['weak_only']:>10}"
        )
        dist = ", ".join(f"{k}: {v}" for k, v in s["rules"].most_common())
        lines.append(f"{'':<10}规则命中分布: {dist}")

    total = sum(s["total"] for s in stats)
    loose = sum(s["loose"] for s in stats)
    strong = sum(s["strong"] for s in stats)
    weak = sum(s["weak_only"] for s in stats)
    lines += [
        "",
        f"合计 {total} 条非合并提交：宽松 {loose} ({pct(loose, total)})，"
        f"严格 {strong} ({pct(strong, total)})",
        f"两个口径之差 {weak} 条 = 仅靠裸 fix 弱规则判定；"
        f"校验：宽松 {loose} − 严格 {strong} = {loose - strong}",
        "",
        "报告第 4.1 节引用本表时必须同时给出两个口径，并说明弱规则的精确率未经人工全量复核。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/evidence.db", type=Path)
    ap.add_argument("--out", default="reports/bugfix_calibration.txt", type=Path)
    args = ap.parse_args()

    if not args.db.exists():
        print(f"存证库不存在：{args.db}", file=sys.stderr)
        return 2
    stats = collect(args.db)
    if not stats:
        print(f"{args.db} 中没有 commit_fact 数据，先跑 `python -m evominer.mining commits`",
              file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(stats, args.db), encoding="utf-8")
    print(f"校准表 → {args.out}")
    for s in stats:
        print(f"  {SHORT.get(s['project'], s['project']):<10}"
              f"{s['total']:>6} 提交  宽松 {s['loose']:>4}  严格 {s['strong']:>4}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
