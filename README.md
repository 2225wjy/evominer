# EvoMiner · Python 开源项目演化挖掘与契约化符号执行缺陷检测平台

开源软件基础课程大作业。以知名 Python 开源项目为对象，先从 git 历史与 bug 报告中挖掘缺陷易发规律，
再用 AST/CST 静态定位高风险函数、icontract 注入契约、crosshair 符号执行求解反例，目标是发现真实 bug 并提交上游。

## 文档

- **[分工方案](docs/分工方案.md)** — 组员信息、模块划分、两周时间线、提交规范（先读这个）
- **[协作规范](CONTRIBUTING.md)** — 分支、commit message、PR 评审
- **[接口约定](docs/接口约定.md)** — 模块间冻结的数据类与数据库 schema
- **[M1 实现说明](docs/M1_实现说明.md)** · **[M2 实现说明](docs/M2_实现说明.md)** — 方法、实测结论与踩坑
- **[附录：缺陷修复判定规则](docs/附录_判定规则.md)** — 由 `python -m evominer.mining rules` 导出
- **[docs/reviews/](docs/reviews/)** — PR 互审记录（团队协作证据）

## 模块

| 包 | 职责 | 核心库 |
|----|------|--------|
| `evominer.mining` | 演化挖掘：commit / issue 采集与统计 | GitPython, requests, beautifulsoup4 |
| `evominer.structure` | 程序结构分析：静态指标与缺陷模式定位 | ast, libcst, lolviz, pysnooper |
| `evominer.contracts` | 契约注入与符号执行挖 bug | icontract, crosshair-tool, z3-solver |
| `evominer.quality` | 覆盖率度量、关系代数分析、实证报告 | coverage, coddpiece, pytest, jupyter |

## 当前进度

以下用例数由 `pytest --collect-only` 实测统计，覆盖率由 `coverage report` 实测。

| 模块 | 状态 | 说明 |
|------|------|------|
| 接口冻结 / 存证库 | **已合入 main** | schema v2；34 个用例。现存 `data/evidence.db`：15012 条 commit_fact、25007 条 commit_file、706 条 issue、9 次 analysis_run |
| M1 演化挖掘 | **已合入 main** | 172 个用例；flask / jinja / requests 三项目共 10892 条非合并提交已入库 |
| M2 结构分析 | **已合入 main** | 71 个用例；ast 函数级指标 + 6 条 libcst 缺陷模式 + churn 加权排序 + pysnooper 触达验证 + lolviz 出图 |
| M3 契约与符号执行 | **已合入 main** | 151 个用例；三级契约模板 + libcst 注入 icontract + crosshair 执行 + 反例最小化 + hunt 流水线持久化 |
| 端到端 | **已合入 main** | `tests/test_e2e_pipeline.py` 离线跑通"扫描 → 存证 → 指标"全链路 |
| M4 质量保障与报告 | 分支 `feat/m4-quality` **待合并** | coddpiece 关系代数层 `quality/algebra.py`、触达率度量 `quality/reach.py`、notebook 01/03、需求分析与质量保障两章初稿 |

**合计 429 个用例全通过，行覆盖率 96%**（2644 statements / 106 miss，门禁 `fail_under=80`）。

### 尚未完成（提交前必须处理）

- `candidate_function` 与 `finding` 两张表在三个真实项目上**仍是 0 行**：M2 排序与 M3 hunt
  目前只被测试夹具驱动过，尚未对 flask / jinja / requests 实跑，因此第 6 章"缺陷发现"还没有真实数据。
- **上游 issue 未提交**（课程加分项），`reports/repro/` 尚不存在。
- `reports/bugfix_calibration.txt`（12/17 生成）与 `reports/metrics_*.md`（12/19 生成）口径不一致：
  flask 宽松判定分别是 443 (11.6%) 与 425 (11.1%)。校准表早于分类器修正，**必须重跑后才能进报告**。
- 最终大作业报告（毕业设计式章节结构的 PDF）尚未产出。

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
