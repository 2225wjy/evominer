# 评审记录 · PR #1（M2 静态指标与混合评分）

| 项 | 值 |
|---|---|
| 日期 | 2026-12-17 |
| 评审人 | 成员1 王佳滢（M1 owner，互审配对 M1↔M2） |
| 被评审 | `pull/1`（head `247cc31`，已合并为 `22008f0`） |
| 结论 | **1 个阻塞级缺陷 + 1 个覆盖遗漏**，需由作者提修复 PR |
| 验证环境 | macOS arm64 / Python 3.12.14 / 本地克隆的 flask·requests·jinja |
| 配套补丁 | [PR1-M2-suggested.patch](PR1-M2-suggested.patch)，14 增 12 删，仅动 `evominer/structure/metrics.py` |

作者应用方式（**请你自己提交，工作量与 commit 归属才归你**）：

```bash
git checkout -b fix/m2-type-hint-coverage
git apply docs/reviews/PR1-M2-suggested.patch
python -m pytest tests/test_structure_metrics.py tests/test_scoring.py -q   # 应 22 passed
python -m pytest tests/ -q                                                  # 应 158 passed, 2 skipped
git commit -am "fix(structure): 注解覆盖率剔除 self 并收集条件定义的函数"
git push -u origin fix/m2-type-hint-coverage
```

---

对已合并的 #1 做事后评审（M1↔M2 互审）。代码已在 main，用这份记录跟踪修复。

写得好的地方：规则集中、docstring 写清了指标口径、`test_weights_sum_to_one` 这类不变量测试、`blend_churn` 用 log1p 压长尾。

## 1. `self` 计入注解覆盖率（阻塞级）

`_signature_hints` 把 `self`/`cls` 算进分母，而方法按惯例不给 `self` 写注解，于是**任何方法的 `type_hint_coverage` 永远到不了 1.0**。

在 `pallets/jinja` 抽样 33 个生产源码文件、759 个函数定义实测：

| 情形 | 被判「注解不完整」 |
|---|---|
| 现状 | **564 / 759（74.3%）** |
| 排除 self 后 | 22 / 759（2.9%） |

其中 542 个纯粹因为是类方法被罚。`WEIGHTS["type_hints"] = 0.20` 的罚分只落在方法上、模块函数拿不到，`score` 实际退化成「方法 高于 模块函数」的噪声。M3 按 score 降序花符号执行预算，等于把钱花在「是不是方法」而不是「是不是高风险」。

最小复现（两者注解都完整，差距全来自 `self`）：

```python
class Environment:
    def compile(self, source: str, name: str | None = None) -> str: ...

def top_level(source: str) -> str: ...
```

`compile` coverage 0.75 / score **21.17**；`top_level` coverage 1.0 / score **1.17**。

修法：`positional[0].arg in ("self", "cls")` 时剔除首参。

对 **main 上已合并的代码**复测（`pallets/jinja` 抽样 33 个生产源码文件）：

| 指标 | 实测 |
|---|---|
| `analyze_module` 找到的函数定义 | 732 |
| 被判「注解不完整」 | **555（75.8%）** |
| 因条件定义被整体漏掉 | 27（3.7%） |

被高估最严重的真实例子 —— `jinja2/lexer.py` 的 `tokeniter(self, ...)`，注解其实写得很完整：

```
params(含 self) = 5      coverage = 0.833     has_type_hints = False
现状 score = 80.62   →   剔除 self 后 score = 60.62
```

**凭空多出 20 分（1.33 倍）**，而且这个函数本身就会排在候选清单很前面，M3 的预算会优先砸在它身上，理由却是"它是个方法"。

## 2. `analyze_module` 漏掉条件定义

`walk` 只下钻 Module / ClassDef / FunctionDef 的 body，写在 `if` / `else` / `try` 里的 `def` 找不到。jinja 实测漏 **27 / 759（3.6%）**，版本兼容层正好是这个写法。

修法：改用 `ast.walk` 收集（`analyze_function` 已跳过嵌套函数体，每个 def 仍只统计一次）；注意 `ast.walk` 是 BFS，需按 `(lineno, col_offset)` 排回源码顺序，否则候选清单顺序不稳定、报告数字无法复现。

## 3. 接口未接上（进度项，不是缺陷）

本 PR 没有 `CandidateFunction` / `EvidenceStore` 的引用，`candidate_function` 表还是空的，M3 拿不到输入。下一步把 `FunctionMetrics` + `ScoreBreakdown.final` 映射成 `CandidateFunction`，字段见 `docs/接口约定.md` v2 段。

`WEIGHTS` 里「待成员1 校准」的部分：`reports/metrics_*.json` 已有文件级 churn 分布，直接拿来定权重，不用另跑。

## 补丁已验证

只动 `evominer/structure/metrics.py`（14 增 12 删），改上面 1、2 两处。**请你自己提修复 PR**，工作量和提交记录才归你。本地 Python 3.12.14 实测：

```bash
python -m pytest tests/test_structure_metrics.py tests/test_scoring.py -q   # 22 passed
python -m pytest tests/ -q                                                  # 158 passed, 2 skipped
```

完整 diff 我这边有现成文件，需要就说。

## 4. 流程：这次没走评审就合并了

PR #1 从创建（16:36）到合并（16:42）隔 6 分钟，`reviews` 与 `comments` 均为 0，也没有指定 reviewer。课程按提交与协作记录计分，评审记录缺失对全组都不利。

已做的补救：给 main 加 required review 的 ruleset（见任务清单），合并前必须有人 approve。以后请等 approve 之后再点 Merge，并且**不要选 squash**——会把 25 次提交压成 1 条。
