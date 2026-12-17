# QWERTY · Python 开源项目演化挖掘与契约化符号执行缺陷检测平台

开源软件基础课程大作业。以知名 Python 开源项目为对象，先从 git 历史与 bug 报告中挖掘缺陷易发规律，
再用 AST/CST 静态定位高风险函数、icontract 注入契约、crosshair 符号执行求解反例，目标是发现真实 bug 并提交上游。

## 文档

- **[分工方案](docs/分工方案.md)** — 组员信息、模块划分、两周时间线、提交规范（先读这个）
- **[协作规范](CONTRIBUTING.md)** — 分支、commit message、PR 评审
- **[接口约定](docs/接口约定.md)** — 模块间冻结的数据类与数据库 schema

## 模块

| 包 | 职责 | 核心库 |
|----|------|--------|
| `qwerty.mining` | 演化挖掘：commit / issue 采集与统计 | GitPython, requests, beautifulsoup4 |
| `qwerty.structure` | 程序结构分析：静态指标与缺陷模式定位 | ast, libcst, lolviz, pysnooper |
| `qwerty.contracts` | 契约注入与符号执行挖 bug | icontract, crosshair-tool, z3-solver |
| `qwerty.quality` | 覆盖率度量、关系代数分析、实证报告 | coverage, coddpiece, pytest, jupyter |

## 快速开始

```bash
pip config set global.index-url https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple
python -m venv pyenv
source pyenv/bin/activate          # Windows: pyenv\Scripts\activate
pip install -r requirements.txt
pytest                            # 跑测试
coverage run -m pytest && coverage report -m
```

依赖版本与三个已知安装坑（`crosshair` 包名、crosshair 的操作系统要求、Python 版本区间）见
[分工方案 §7](docs/分工方案.md#7-环境准备全组统一避免在我机器上能跑)。

## 命名说明

课程要求将项目中某个实体/类/数据库命名为 `qwerty`。本项目落在三处：顶层包 `qwerty/`、
SQLite 数据库 `data/qwerty.db`（连接类 `qwerty.store.QwertyStore`）、核心实体类 `Qwerty`（一条缺陷发现记录）。
