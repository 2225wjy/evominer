# EvoMiner · Python 开源项目演化挖掘与契约化符号执行缺陷检测平台

开源软件基础课程大作业。以知名 Python 开源项目为对象，先从 git 历史与 bug 报告中挖掘缺陷易发规律，
再用 AST/CST 静态定位高风险函数、icontract 注入契约、crosshair 符号执行求解反例，目标是发现真实 bug 并提交上游。

## 文档

- **[分工方案](docs/分工方案.md)** — 组员信息、模块划分、两周时间线、提交规范（先读这个）
- **[协作规范](CONTRIBUTING.md)** — 分支、commit message、PR 评审
- **[接口约定](docs/接口约定.md)** — 模块间冻结的数据类与数据库 schema
- **[需求分析（报告第 2 章）](docs/需求分析.md)** — 四位成员需求合并稿（定稿）
- **[质量保障（报告第 5 章）](docs/质量保障.md)** — 测试策略、用例表、覆盖率门禁与分析能力口径（定稿）
- **[成员4 负责章节](docs/报告_成员4章节.md)** — 摘要、第 2 章、§4.4、第 5 章、§6.4/§6.5、附录 E

## 模块

| 包 | 职责 | 核心库 |
|----|------|--------|
| `evominer.mining` | 演化挖掘：commit / issue 采集与统计 | GitPython, requests, beautifulsoup4 |
| `evominer.structure` | 程序结构分析：静态指标与缺陷模式定位 | ast, libcst, lolviz, pysnooper |
| `evominer.contracts` | 契约注入与符号执行挖 bug | icontract, crosshair-tool, z3-solver |
| `evominer.quality` | 覆盖率度量、关系代数分析、实证报告 | coverage, coddpiece, pytest, jupyter |

## 当前进度

| 模块 | 状态 | 说明 |
|------|------|------|
| 接口冻结 / 存证库 | **已合入 main** | schema v2，四个冻结数据类，`EvidenceStore` 唯一写入入口 |
| M1 演化挖掘 | **已合入 main** | `evominer/mining/` 六个子命令与重命名归并，三项目真实数据已入库 |
| M2 结构分析 | **已合入 main** | `evominer/structure/` 静态指标、6 条模式规则、churn 融合排序、pysnooper 验证、lolviz 可视化 |
| M3 契约与符号执行 | **已合入 main** | `evominer/contracts/` 模板库、注入、crosshair 执行、最小化、verdict 与 hunt 持久化 |
| M4 质量保障与报告 | **已成稿（已合入 main）** | 测试套件（PR #25）、reach / algebra / notebook 01、03（PR #37）、第 2/5 章与报告章节（PR #52、#57）均已合入 main；2026-12-29 基线 469 passed / 0 skipped、行覆盖率 95.15%（3259 statements / 158 miss，门禁 80%）；当前 `main` CI 的 smoke 通过，`test` job 受 M3 F3 夹具与 crosshair-tool 0.0.119 兼容问题影响未通过（见报告 §5.3.2）；摘要、第 2/5 章、§4.4、§6.4/§6.5、附录 E 见 `docs/报告_成员4章节.md`；命名偏差与 PDF 导出待组长/助教确认 |

M1 的方法、实测结论与踩坑记录见 **[docs/M1_实现说明.md](docs/M1_实现说明.md)**。
本地已克隆三个目标项目后即可复现全部数字：

```bash
python -m evominer.mining commits --project jinja --repo data/repos/jinja
python -m evominer.mining metrics --project jinja --md reports/metrics_jinja.md
```

## 环境要求

**Python ≥ 3.10**（`coddpiece` 元数据硬性要求；用 3.9 会让整条 `pip install` 在解析阶段失败，
一个包都装不上）。另需系统 **graphviz**（提供 `dot`），否则 lolviz 能 import 但渲染即崩。

## 快速开始

```bash
python3 --version                  # 必须 >= 3.10
pip config set global.index-url https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple
python3 -m venv pyenv
source pyenv/bin/activate          # Windows: pyenv\Scripts\activate
pip install -r requirements.txt
brew install graphviz              # macOS；Windows/Linux 见分工方案 §7
pytest                             # 跑测试
coverage run -m pytest && coverage report -m
```

实测通过的版本清单与四个安装坑见
[分工方案 §7](docs/分工方案.md#7-环境准备全组统一避免在我机器上能跑)。

## 命名说明

项目正式名 **EvoMiner**：顶层包 `evominer/`、SQLite 数据库 `data/evidence.db`
（连接类 `evominer.store.EvidenceStore`）、核心实体类 `evominer.types.Finding`。

> 课程约束原文要求"将项目中的某个实体/类/数据库名称设置为 `qwerty`"。本组决定不采用该命名，
> 仓库工作树内已无任何 `qwerty` 命名的实体/类/数据库。**该约束项因此未满足，提交前需与助教确认。**
> 详见 [分工方案 §1.3](docs/分工方案.md#13-命名与课程要求的一处偏差提交前必须处理)。
> git 历史中仍保留重命名前的路径与提交信息——历史是协作与工作量的评分依据，不做改写。
>
> 例外：`reports/repro/findings_2026-12-25.json` 是 2026-12-25 那次 hunt 运行的原始证据导出，
> 其中记录的注入别名与哨兵字符串是当时实际生成的内容，**故意不随重命名修改**，
> 否则等于篡改实验记录。
