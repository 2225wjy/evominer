# M3 已知缺陷夹具回归

> 以下模块为人工构造的确定性验证夹具，不属于真实开源项目缺陷，不能作为上游 issue 提交。
> 数据来源：`python -m evominer.contracts.fixture_cli` 的实测输出；每次运行复制到全新临时仓库与数据库。

| 夹具 | 类别 | 目标 | 最小复现 | 实际异常 | verdict / 置信度 | 结果 |
|---|---|---|---|---|---|---|
| F1-boundary-index | boundary | `boundary_index.py:nth_item` | `nth_item([], 0)` | IndexError | real_bug / medium | 通过 |
| F2-return-contract | return_contract | `return_contract.py:status_label` | `status_label(False)` | ViolationError | real_bug / medium | 通过 |
| F3-exception-semantics | exception_semantics | `exception_semantics.py:decay_ratio` | `decay_ratio(0, 1)` | ZeroDivisionError | real_bug / medium | 通过 |

汇总：**3/3 通过**。

## 逐项说明

1. **F1 边界条件**：模板从 `values: list[int]`、`index: int` 与 `-> int` 生成高置信度类型契约；docstring `index must be non-negative` 生成低置信度下界。契约没有保证列表非空或下标小于长度，`nth_item([], 0)` 触发 `IndexError`。
2. **F2 返回值契约**：`status_label(flag: bool) -> str` 的返回注解生成 `@require/@ensure`，`flag=False` 分支故意返回 `int 0`，调用真实触发 `icontract.ViolationError`。
3. **F3 异常语义**：docstring `count must be positive` 只限制 `count>0`，实现却用 `count-1` 作分母；最小合法边界输入 `decay_ratio(0, 1)` 触发 `ZeroDivisionError`。

三次运行均在独立候选目录保存注入副本；入库的四行复现脚本带模块 SHA-256，并被回归测试再次 `exec` 捕获预期异常。`real_bug / medium` 沿用 #14 的保守口径：真实上游报告前仍需人工确认类型注解与自然语言契约是否与维护者意图一致。

## 本次本地环境

下表是**成员3本机 Windows / Python 3.12.13** 的实测口径（libcst 使用纯 Python 解析回退），与 `docs/分工方案.md §7.1` 的团队参考环境或 Linux CI 安装版本可能不同；报告横向比较时请同时记录环境，不能把本表当作全组统一版本。

| 工具 | 版本 |
|---|---|
| Python | 3.12.13 |
| libcst | 1.3.1（纯 Python 解析模式） |
| icontract | 2.7.3 |
| crosshair-tool | 0.0.118 |
| z3-solver | 5.5.0.0 |

Linux CI 使用 `requirements.txt` 安装环境并运行同一夹具测试。
