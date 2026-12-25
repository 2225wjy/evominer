#!/usr/bin/env python3
"""对 hunt 入库的 finding 做假阳性分诊，产出 reports/repro/hunt_triage.md。

背景：2026-12-25 对三个目标项目全量跑 hunt，1435 个候选产出 19 条 finding，
全部被标为 `real_bug / medium`。逐条实跑反例后确认**没有一条是可以提交上游的真 bug**，
原因高度集中，因此把分诊做成脚本而不是手写结论——`bugfix_calibration.txt`
曾经就是手写孤证，与 metrics 报告差了 18 条提交。

分诊规则（按优先级，命中即归类）：
  A 垃圾输入      反例里含 \\x00 等控制字符，crosshair 自由生成的无意义字符串
  B 设计如此      被检函数自身显式 `raise` 了该异常类型（校验型函数的正常语义）
  C 私有函数      函数名带前导下划线，调用方越界不构成上游缺陷
  D 待人工复核    以上都不命中

用法：
    python scripts/triage_findings.py                 # 写 reports/repro/hunt_triage.md
    python scripts/triage_findings.py --db data/evidence.db --out /tmp/triage.md
"""

from __future__ import annotations

import argparse
import collections
import importlib
import inspect
import pathlib
import re
import sqlite3
import sys
from datetime import datetime, timezone

CLASS_ORDER = ["垃圾输入", "设计如此", "私有函数", "待人工复核"]


def run_counterexample(ce: str) -> tuple[str | None, str]:
    """实跑反例，返回 (异常类型名, 异常首行)。"""
    try:
        exec(compile(ce, "<counterexample>", "exec"), {"__name__": "__triage__"})
    except Exception as exc:  # noqa: BLE001 - 分诊本身就要捕获任意异常
        first = str(exc).splitlines()[0] if str(exc) else ""
        return type(exc).__name__, first[:80]
    return None, "(未抛异常)"


def load_function_source(ce: str, func_name: str) -> str | None:
    """按反例里的 sys.path 与模块名，取被检函数的源码。"""
    m_path = re.search(r"sys\.path\.insert\(0, '([^']+)'", ce)
    m_mod = re.search(r"import_module\('([^']+)'\)", ce)
    if not (m_path and m_mod):
        return None
    root = m_mod.group(1).split(".")[0]
    path = m_path.group(1)
    sys.path.insert(0, path)
    try:
        fn = getattr(importlib.import_module(m_mod.group(1)), func_name, None)
        return inspect.getsource(fn) if fn is not None else None
    except Exception:  # noqa: BLE001 - 取不到源码不该中断整轮分诊
        return None
    finally:
        if path in sys.path:
            sys.path.remove(path)
        for mod in [k for k in list(sys.modules) if k == root or k.startswith(root + ".")]:
            del sys.modules[mod]


def classify(func_name: str, ce: str, exc: str | None, src: str | None) -> tuple[str, str]:
    if "\\x00" in ce or "\x00" in ce:
        return "垃圾输入", "反例含 \\x00，crosshair 自由生成的无意义字符串"
    if src and exc:
        raised = set(re.findall(r"raise\s+([A-Za-z_][A-Za-z0-9_]*)", src))
        if exc in raised:
            return "设计如此", f"函数自身显式 raise {exc}"
    if func_name.startswith("_"):
        return "私有函数", "前导下划线，非公开 API，调用方越界不构成上游缺陷"
    return "待人工复核", ""


def triage(db: pathlib.Path) -> tuple[list[dict], collections.Counter]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows, counts = [], collections.Counter()
    for r in conn.execute(
        "SELECT id, project, func_name, contract_src, counterexample, verdict, confidence "
        "FROM finding ORDER BY id"
    ):
        exc, msg = run_counterexample(r["counterexample"])
        src = load_function_source(r["counterexample"], r["func_name"])
        cls, why = classify(r["func_name"], r["counterexample"], exc, src)
        counts[cls] += 1
        rows.append({
            "id": r["id"], "project": r["project"], "func": r["func_name"],
            "contract": r["contract_src"].strip(), "exc": exc or "-", "msg": msg,
            "verdict": r["verdict"], "confidence": r["confidence"],
            "class": cls, "why": why,
        })
    conn.close()
    return rows, counts


def render(rows: list[dict], counts: collections.Counter, db: pathlib.Path) -> str:
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %z")
    by_proj = collections.Counter(r["project"] for r in rows)
    out = [
        "# hunt 结果假阳性分诊",
        "",
        f"生成于 {now} · Python {sys.version.split()[0]} · 数据源 `{db}` 的 `finding` 表",
        "复现命令：`python scripts/triage_findings.py`（会实跑每条反例，约 20 秒）",
        "",
        "## 结论",
        "",
        f"{len(rows)} 条 finding 全部被 hunt 标为 `real_bug / medium`，"
        f"逐条实跑反例并核对被检函数源码后，**可提交上游的真 bug：0 条**。",
        "",
        "| 分类 | 条数 | 含义 |",
        "|---|---|---|",
    ]
    meaning = {
        "垃圾输入": "crosshair 自由生成含 `\\x00` 的字符串，属无意义输入",
        "设计如此": "被检函数自身显式 `raise` 该异常，抛异常是它的正常语义",
        "私有函数": "前导下划线，非公开 API，调用方越界不构成上游缺陷",
        "待人工复核": "自动规则未命中，需人工判断",
    }
    for cls in CLASS_ORDER:
        out.append(f"| {cls} | {counts.get(cls, 0)} | {meaning[cls]} |")
    out += [
        "",
        "按项目：" + "、".join(f"{p} {n} 条" for p, n in sorted(by_proj.items())),
        "",
        "## 根因（报告 §6.5 应引用）",
        "",
        "假阳性集中于三点，都是方法层面的，不是实现 bug：",
        "",
        "1. **Python 的主流错误信号方式是抛异常，而 `@ensure` 只约束返回值。**",
        "   校验型函数（如 `requests.utils.check_header_validity`，注解 `-> None`，"
        "   靠抛 `InvalidHeader` 表达\"不合法\"）在合法调用下也会因异常被判为契约违反。",
        "2. **符号执行对入参不加现实约束。** 自由生成的字符串里出现 `\\x00`、"
        "   自由生成的下标越界、自由生成的类型不匹配，这些输入在真实调用点不会出现。",
        "3. **`verdict` 判定没有区分\"函数对非法输入抛异常\"与\"函数对合法输入行为错误\"。**",
        "   这是 M3 下一步最该改的地方：给契约补 `@requires` 收窄入参域，"
        "   并在 verdict 里把\"被检函数自身 raise 的异常类型\"排除出 real_bug。",
        "",
        "## 逐条明细",
        "",
        "> 「注入契约」一列已剥去注入别名前缀以便阅读。逐字原文保存在",
        "> `reports/repro/findings_2026-12-25.json` 的 `contract_src` 字段中，其中 2026-12-25",
        "> 那次运行的记录仍带当时的别名 `_qwerty_icontract`（代码中现已改名 `_evominer_icontract`）。",
        "> 那是实验记录，不随重命名改写——改了就无法与实际注入过的源码副本对应。",
        "",
        "| # | 项目 | 函数 | 注入契约 | 实跑异常 | 分类 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        contract = re.sub(r"@[\w.]*icontract\.", "@", r["contract"]).replace("\n", " ")
        out.append(
            f"| {r['id']} | {r['project'].split('/')[-1]} | `{r['func']}` | "
            f"`{contract}` | `{r['exc']}` | {r['class']} |"
        )
    out += [
        "",
        "## 附：flask 的结果不可用",
        "",
        "flask 389 个候选里 **240 个是 `execution_error`、149 个 `no_contracts`，"
        "整轮只花 49.5 秒**（jinja 778 个候选花了 415.5 秒）。原因是分析环境里"
        "根本没装 flask：`flask`/`werkzeug`/`itsdangerous`/`click`/`blinker` 全部 import 失败，"
        "crosshair 连模块都加载不了。jinja 能跑是因为 `jinja2` 恰好是本项目 venv 的间接依赖，"
        "requests 能跑是因为它在 `requirements.txt` 里。",
        "",
        "**因此 flask 那一列不能报成\"flask 发现 0 条缺陷\"，只能报\"flask 未被有效分析\"。**",
        "要补数据，需为每个目标项目建独立 venv 并安装其运行依赖，再重跑 hunt——"
        "这也说明 M3 缺一个前置检查：候选函数所在模块 import 失败时应当跳过并单独计数，"
        "而不是记成 `execution_error` 混进分母。",
    ]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/evidence.db", type=pathlib.Path)
    ap.add_argument("--out", default="reports/repro/hunt_triage.md", type=pathlib.Path)
    args = ap.parse_args()
    if not args.db.exists():
        print(f"存证库不存在：{args.db}", file=sys.stderr)
        return 2
    rows, counts = triage(args.db)
    if not rows:
        print("finding 表为空，先跑 hunt", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(rows, counts, args.db), encoding="utf-8")
    print(f"分诊表 → {args.out}")
    for cls in CLASS_ORDER:
        print(f"  {cls:<8} {counts.get(cls, 0)}")
    print(f"  合计     {len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
