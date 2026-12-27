#!/usr/bin/env python3
"""把分散的章节文件按毕业设计顺序拼装成单一报告稿。

设计原则：

- **不重写任何组员正文**。所有段落逐字取自源文件，只做标题层级归一与顺序编排。
- 缺口以显式占位块插入，标注责任人与已备素材，不用假文字填充。
- 标题层级按**编号本身**推导（``2`` → 二级、``2.1`` → 三级、``2.3.1`` → 四级），
  不依赖作者写的 ``#`` 个数——成员4 的稿子里 2.4–2.8 与 5.3–5.6 都写成了 ``####``，
  直接拼装会得到错误的目录层级。
- 解析时跳过代码围栏，否则 bash 代码块里的 ``# 注释`` 会被当成标题。
- 可重复执行：组员补完章节后重跑即可，末尾打印装配清单。

用法::

    python scripts/assemble_report.py           # 写 docs/大作业报告_合并稿.md
    python scripts/assemble_report.py --check    # 只打印装配清单，不写文件
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
OUTPUT = DOCS / "大作业报告_合并稿.md"

HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
FENCE = re.compile(r"^\s*(```|~~~)")
HRULE = re.compile(r"^\s*-{3,}\s*$")
# 标题里的章节号：取「点最多」的那个，例如「第 6 章 6.4 研究问题」→ 6.4
SECTION_NO = re.compile(r"\d+(?:\.\d+)*")

M1 = "报告_成员1章节.md"
M2 = "报告_成员2章节.md"
M4 = "报告_成员4章节.md"


@dataclass
class Block:
    """源文件里一个标题及其正文。"""

    level: int
    title: str
    lines: list[str] = field(default_factory=list)


def parse(path: Path) -> list[Block]:
    """按标题切分 markdown（跳过代码围栏）。标题前的内容归入 level 0。"""
    blocks: list[Block] = [Block(level=0, title="")]
    fenced = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            fenced = not fenced
            blocks[-1].lines.append(line)
            continue
        m = None if fenced else HEADING.match(line)
        if m:
            blocks.append(Block(level=len(m.group(1)), title=m.group(2).strip()))
        else:
            blocks[-1].lines.append(line)
    return blocks


def extract(blocks: list[Block], pattern: str) -> list[Block]:
    """取标题匹配的块及其全部子孙（直到出现原始层级 <= 它的块）。"""
    pat = re.compile(pattern)
    for i, b in enumerate(blocks):
        if b.level > 0 and pat.search(b.title):
            out = [b]
            for child in blocks[i + 1 :]:
                if child.level <= b.level:
                    break
                out.append(child)
            return out
    return []


def level_for(title: str, fallback: int = 2) -> int:
    """按标题里的章节号推导层级：2 → 2，2.1 → 3，2.3.1 → 4。"""
    nums = SECTION_NO.findall(title)
    if not nums:
        return fallback
    deepest = max(nums, key=lambda n: n.count("."))
    return min(deepest.count(".") + 2, 6)


def render(
    blocks: list[Block],
    *,
    retitle: str | None = None,
    fallback: int = 2,
    honor_levels: bool = False,
) -> str:
    """渲染一组块，标题层级按编号归一。retitle 只改第一个块的标题。

    honor_levels 为真时直接采用 ``Block.level``（供 renumber_sub 已算好层级的场合）。
    """
    parts: list[str] = []
    for i, b in enumerate(blocks):
        title = retitle if (i == 0 and retitle) else b.title
        if i == 0 and retitle:
            level = fallback
        elif honor_levels:
            level = b.level
        else:
            level = level_for(title, fallback)
        body = "\n".join(ln for ln in b.lines if not HRULE.match(ln)).strip("\n")
        head = "#" * level
        parts.append(f"{head} {title}\n\n{body}" if body else f"{head} {title}")
    return "\n\n".join(p for p in parts if p.strip())


def renumber_sub(blocks: list[Block], parent_no: str) -> list[Block]:
    """把父节的子节按顺序重编为「parent_no.N」，无编号小标题再降一级。

    成员2 的第 3 章补充并入 §3.5 后，子节仍叫 3.1 / 3.4，会与成员1 的
    3.1 / 3.4 在目录里重号，这里做机械重编，不改正文内容。
    """
    out: list[Block] = [blocks[0]]
    n = 0
    for b in blocks[1:]:
        if SECTION_NO.match(b.title):
            n += 1
            title = SECTION_NO.sub(f"{parent_no}.{n}", b.title, count=1)
            out.append(Block(level=4, title=title, lines=b.lines))
        else:
            out.append(Block(level=5, title=b.title, lines=b.lines))
    return out


def placeholder(title: str, level: int, owner: str, need: str, materials: list[str]) -> str:
    """缺口占位块——不含任何代写正文。"""
    mats = "\n".join(f"> - {m}" for m in materials)
    return (
        f"{'#' * level} {title}\n\n"
        f"> **【待写 · 责任人：{owner}】** {need}\n"
        f">\n"
        f"> 已备素材（可直接引用，勿手填数字）：\n{mats}"
    )


def member_table() -> str:
    """从分工方案 §0 抽组员信息表（课程要求首页注明组员信息）。"""
    got = extract(parse(DOCS / "分工方案.md"), r"^0\.\s*组员信息")
    if not got:
        return "> 【待补】组员信息表未找到，请从 docs/分工方案.md §0 复制。"
    body = "\n".join(ln for ln in got[0].lines if not HRULE.match(ln)).strip()
    return body or "> 【待补】组员信息表为空。"


CH6_LEAD = """## 第 6 章 实证分析结果

> **责任人：成员3 + 成员4。** 本章数据表由脚本与存证库生成，禁止手填。
> §6.4 / §6.5 正文取自 `docs/报告_成员4章节.md`（成员4 已独立复算并标注数据口径）。

### 6.1 演化规律

【已备】三项目全表见 `reports/metrics_{flask,jinja,requests}.md`，合计 **10892 条非合并提交**
（复现：`python -m evominer.mining metrics`）。

最有价值的实测结果是**同一假设在三个项目上结论不一致**——「高 churn 文件更容易出缺陷」
在 requests 上强成立、jinja 上弱成立、flask 上根本不成立：

| 项目 | 高 churn 文件缺陷修复占比 | 低 churn | 倍数 | 高 churn 文件数 |
|---|---|---|---|---|
| `psf/requests` | 10.5% | 2.8% | **3.71×** | 50 |
| `pallets/jinja` | 14.4% | 11.0% | **1.31×** | 41 |
| `pallets/flask` | 11.6% | 11.8% | **0.98×** | 29 |

> **【待写 · 成员4】** 这张表必须配解释，不能只列数。**报告只报支持假设的数据是最常见的失分点，
> 这里恰好有一个反例，要用起来。** 可切入角度：三项目体量与模块边界不同（flask 的高 churn 集中在
> `src/flask/app.py` 这类核心文件，其缺陷修复占比与全局持平，说明 churn 在成熟核心模块上失去区分力）；
> 高/低 churn 的切分阈值本身会影响倍数。

![图 6-1 缺陷修复提交占比](../reports/figures/bugfix_ratio.svg)

![图 6-2 高 churn 文件 Top-N](../reports/figures/churn_top_files.svg)

![图 6-3 修复间隔分布](../reports/figures/repair_interval_hist.svg)

![图 6-4 作者—模块耦合度](../reports/figures/author_module_coupling.svg)

### 6.2 结构风险分布

【已备】`reports/structure_summary.md`：

| 项目 | 候选函数 | 源码文件 | 命中模式函数 | except-pass | unchecked-index | 最高分 | 耗时 |
|---|---|---|---|---|---|---|---|
| `pallets/flask` | 389 | 20 | 19 | 3 | 15 | 26.28 | 3.83s |
| `pallets/jinja` | 778 | 23 | 24 | 16 | 8 | 41.2 | 8.12s |
| `psf/requests` | 268 | 16 | 10 | 5 | 5 | 28.68 | 3.21s |

pysnooper 动态触达（`reports/structure_jinja_trace.md`，jinja）：候选 778 → 实际被执行 **545，触达率 70.05%**，
未触达 233 个按 0.5 降权；追踪耗时 117.1s；jinja 自身 pytest 910 passed / 1 failed
（pysnooper 内部 IndexError，属工具限制，正文要说明，不要藏）。

### 6.3 缺陷发现结果

已知缺陷夹具回归 **3/3 通过**（`reports/repro/known_defects.md`）：

| 夹具 | 目标 | 最小复现 | 实际异常 | verdict |
|---|---|---|---|---|
| F1-boundary-index | `boundary_index.py:nth_item` | `nth_item([], 0)` | IndexError | real_bug / medium |
| F2-return-contract | `return_contract.py:status_label` | `status_label(False)` | ViolationError | real_bug / medium |
| F3-exception-semantics | `exception_semantics.py:decay_ratio` | `decay_ratio(0, 1)` | ZeroDivisionError | real_bug / medium |

真实开源项目全量 hunt 产出 **19 条 finding**（jinja 12 / requests 7 / flask 0），
逐条执行反例并阅读目标函数后，**可提交上游的为 0 条**
（`reports/repro/hunt_triage.md`：垃圾输入 8 / 设计如此 3 / 私有函数 2 / 待人工复核 6）。

> **口径必须与 `reports/repro/upstream_issues.md` 一致**：真实上游 issue **0 条**，夹具不冒充发现。
> 加分项没拿到就是没拿到，虚报被发现的代价远大于没有加分。
>
> **flask 那一列是无效值，不是 0 缺陷**：flask 及其依赖（werkzeug / itsdangerous / click / blinker）
> 未装入分析 venv，crosshair 无法 import 目标模块，整轮仅耗时 49.5s。
> 报告必须写「flask 未被有效分析」，绝不能写「flask 0 缺陷」。

![图 6-5 finding 按 verdict 分组](../reports/figures/findings_by_verdict.svg)

![图 6-6 高/低 churn 桶契约违反密度](../reports/figures/churn_finding_density.svg)

> **【统稿待办 · 成员4】** 图 6-5、图 6-6 与 notebook 01/03 的已提交输出目前仍来自
> **离线演示夹具库**（输出首行为「数据库: 离线演示夹具库」，finding 总数显示 6 而非 19）。
> 定稿前必须用真实 `data/evidence.db` 重跑并重新提交，否则图示数字与正文表格不一致。"""

APPENDIX = """## 附录

### 附录 A 组员分工表

见本文开头「组员信息」表；完整版含每人模块归属与 commit 要求见 `docs/分工方案.md` §0 与 §3。

### 附录 B 复现步骤

见 `README.md` 与 `docs/分工方案.md` §7。关键约束：Python 3.12；符号执行工具的 PyPI 包名是
`crosshair-tool`（`crosshair` 是无关占位包）；lolviz 需系统 graphviz（`brew install graphviz`），
缺 `dot` 时 `test_viz.py` 会**跳过而非失败**，覆盖率静默下降。

### 附录 C 缺陷修复判定规则表

见 `docs/附录_判定规则.md`（由 `python -m evominer.mining rules` 导出）。

### 附录 D 上游 issue 清单

**0 条**；准入清单与未提交原因见 `reports/repro/upstream_issues.md`。"""

REFERENCES = """## 参考文献

> 以下四条学术引用已于 2026-12-25 通过 Crossref API 按 DOI 逐字段核实。
> 工具类引用的版本号取自实测环境（`pip freeze`），非文档转抄。

1. Nagappan, N., Ball, T. *Use of Relative Code Churn Measures to Predict System Defect Density.*
   ICSE 2005, pp. 284–292. DOI: 10.1145/1062455.1062514
2. King, J. C. *Symbolic Execution and Program Testing.*
   Communications of the ACM, 1976, 19(7): 385–394. DOI: 10.1145/360248.360252
3. Cadar, C., Sen, K. *Symbolic Execution for Software Testing: Three Decades Later.*
   Communications of the ACM, 2013, 56(2): 82–90. DOI: 10.1145/2408776.2408795
4. Meyer, B. *Applying "Design by Contract".*
   IEEE Computer, 1992, 25(10): 40–51. DOI: 10.1109/2.161279
5. crosshair-tool 0.0.118 — 符号执行工具，https://pypi.org/project/crosshair-tool/
6. icontract 2.7.3 — Design by Contract 库，https://pypi.org/project/icontract/
7. libcst 1.10.0 — 具体语法树库，https://pypi.org/project/libcst/
8. coddpiece 1.0.0 — 关系代数教学库（DB-API 2.0），https://pypi.org/project/coddpiece/"""


def build() -> tuple[str, list[str], list[str]]:
    """装配全文，返回 (正文, 装配清单, 缺口清单)。"""
    m1 = parse(DOCS / M1)
    m2 = parse(DOCS / M2)
    m4 = parse(DOCS / M4) if (DOCS / M4).exists() else []
    manifest: list[str] = []
    gaps: list[str] = []
    out: list[str] = []

    def add(text: str, note: str, gap: str | None = None) -> None:
        if not text.strip():
            gaps.append(f"{note} —— 源文件里没找到，未装配")
            return
        out.append(text.strip("\n"))
        manifest.append(note)
        if gap:
            gaps.append(gap)

    # ---- 封面 ----
    add(
        "# EvoMiner：面向 Python 开源项目的演化挖掘与契约化符号执行缺陷检测平台\n\n"
        "**开源软件基础 课程大作业报告**\n\n## 组员信息\n\n" + member_table(),
        "封面 + 组员信息表 ← docs/分工方案.md §0",
    )

    # ---- 摘要 ----
    abs_ = extract(m4, r"^封面与摘要")
    if abs_:
        add(render(abs_, retitle="摘要", fallback=2), "摘要 ← 报告_成员4章节.md「封面与摘要」（成稿）")
    else:
        add(
            placeholder("摘要", 2, "成员4（崔宇寅）", "300 字摘要 + 5 个关键词。", []),
            "摘要 = 占位",
            "摘要缺失（成员4）",
        )

    # ---- 第 1 章 ----
    add(render(extract(m1, r"^第\s*1\s*章"), fallback=2), "第 1 章 绪论 ← 报告_成员1章节.md（成稿）")

    # ---- 第 2 章（成员4 定稿，已 100% 覆盖 docs/需求分析.md，不重复装配）----
    add(
        render(extract(m4, r"^第\s*2\s*章"), retitle="第 2 章 需求分析", fallback=2),
        "第 2 章 需求分析 ← 报告_成员4章节.md（定稿；docs/需求分析.md 为其底稿，不重复装配）",
    )

    # ---- 第 3 章 ----
    add(render(extract(m1, r"^第\s*3\s*章"), fallback=2), "第 3 章 总体设计 ← 报告_成员1章节.md（成稿）")
    m2ch3 = extract(m2, r"^第\s*3\s*章")
    if m2ch3:
        add(
            render(
                renumber_sub(m2ch3, "3.5"),
                retitle="3.5 补充：数据流图与 M2 侧设计决策（成员2）",
                fallback=3,
                honor_levels=True,
            )
            + "\n\n> **【统稿待办 · 成员4】** 上面两小节原编号为 3.1 / 3.4，与成员1 的 3.1 / 3.4 重号，"
            "此处已机械重编为 3.5.1 / 3.5.2 并降一级（正文未改）。定稿前决定："
            "并入 3.1 / 3.4，或保留为独立 3.5。",
            "§3.5 ← 报告_成员2章节.md 第 3 章补充（成稿，子节已重编为 3.5.1/3.5.2）",
        )

    # ---- 第 4 章 ----
    out.append("## 第 4 章 详细设计与实现")
    manifest.append("第 4 章 章标题（新增）")

    add(
        render(extract(m1, r"4\.1"), retitle="4.1 M1 演化挖掘子系统", fallback=3),
        "§4.1 M1 ← 报告_成员1章节.md（成稿）",
    )
    add(
        render(extract(m2, r"4\.2"), retitle="4.2 M2 程序结构分析子系统", fallback=3),
        "§4.2 M2 ← 报告_成员2章节.md（成稿）",
    )
    add(
        placeholder(
            "4.3 M3 契约注入与符号执行子系统",
            3,
            "成员3（胡盼盼）",
            "本节正文仓库内仍不存在，需从零撰写约 1800 字。建议结构参照 §4.1 / §4.2：方法 → 实现 → 实测 → 局限。\n"
            "> 必须包含：契约模板的三级来源（类型注解 / 原有 assert / docstring 自然语言约束）及各自置信度；"
            "crosshair 在何种情况下给不出反例（超时、C 扩展、动态属性、IO）——这是本节技术含量的主要来源；"
            "PR #54 新增的假阳性收敛逻辑（`analyze_function_semantics`：显式 raise、含 NUL 的无效输入、"
            "私有函数改判 `bad_contract`）应当写进实现与实测两节。\n"
            "> 环境口径需注明 `known_defects.md` 记录的是成员3 本机 Windows / Python 3.12.13，"
            "与团队参考环境及 Linux CI 不同。\n"
            "> **如实写明**：三枚回归夹具是人工构造的，不是真实开源项目缺陷；真实项目已提交上游 issue 为 **0 条**。",
            [
                "`reports/repro/known_defects.md` — 夹具回归 3/3 通过",
                "`reports/repro/upstream_issues.md` — 上游提交规范与准入清单（已写明 0 条）",
                "`reports/repro/hunt_triage.md` — 19 条 finding 人工分诊",
                "`reports/repro/findings_2026-12-25.json` — 19 条 finding 原始记录",
                "代码：`evominer/contracts/{templates,injector,runner,minimize,verdict,hunt,package,fixtures}/`",
            ],
        ),
        "§4.3 M3 = 占位",
        "§4.3 M3 正文缺失（成员3）—— 唯一完全空缺章节",
    )
    add(
        render(extract(m4, r"^第\s*4\.4\s*节"), retitle="4.4 M4 质量保障与实证报告子系统", fallback=3),
        "§4.4 M4 ← 报告_成员4章节.md（成稿）",
    )

    # ---- 第 5 章（成员4 定稿，已 100% 覆盖 docs/质量保障.md）----
    add(
        render(extract(m4, r"^第\s*5\s*章"), retitle="第 5 章 测试与质量保障", fallback=2),
        "第 5 章 ← 报告_成员4章节.md（定稿，含测试用例表；docs/质量保障.md 为底稿，不重复装配）",
    )

    # ---- 第 6 章 ----
    add(CH6_LEAD, "第 6 章 6.1–6.3 = 实测数据表（已核出处）+ 图 6-1…6-6")
    add(
        render(extract(m4, r"^第\s*6\s*章\s*6\.4"), retitle="6.4 研究问题的回答", fallback=3),
        "§6.4 ← 报告_成员4章节.md（成稿，含独立复算与数据口径说明）",
    )
    add(
        render(extract(m4, r"^第\s*6\s*章\s*6\.5"), retitle="6.5 讨论与威胁到效度的因素", fallback=3),
        "§6.5 ← 报告_成员4章节.md（成稿）",
    )
    gaps.append("§6.1 表格缺分析正文（成员4）")

    # ---- 第 7 章 ----
    add(render(extract(m2, r"^第\s*7\s*章"), fallback=2), "第 7 章 总结与展望 ← 报告_成员2章节.md（成稿）")

    # ---- 附录 ----
    add(APPENDIX, "附录 A–D ← 分工方案 / README / 附录_判定规则.md")
    add(render(extract(m4, r"^附录\s*E"), fallback=3), "附录 E ← 报告_成员4章节.md（成稿）")

    add(REFERENCES, "参考文献 ← 骨架中已核实的 8 条")

    text = "\n\n".join(out) + "\n"
    header = (
        "<!-- 本文件由 scripts/assemble_report.py 自动生成，请勿手工编辑。 -->\n"
        "<!-- 修改请改源章节文件后重跑：python scripts/assemble_report.py -->\n\n"
    )
    return header + text, manifest, gaps


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="只打印装配清单，不写文件")
    args = ap.parse_args()

    text, manifest, gaps = build()
    print("装配清单：")
    for i, m in enumerate(manifest, 1):
        print(f"  {i:2d}. {m}")
    print(f"\n已装配 {len(manifest)} 块；缺口 {len(gaps)} 项：")
    for g in gaps:
        print(f"  ✗ {g}")

    if args.check:
        return 0

    OUTPUT.write_text(text, encoding="utf-8")
    chars = len(re.sub(r"\s", "", text))
    print(f"\n已写入 {OUTPUT.relative_to(ROOT)}（{len(text.splitlines())} 行，约 {chars} 字）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
