# 复审记录 · PR #9（M2 注解覆盖率修复）

| 项 | 值 |
|---|---|
| 日期 | 2026-12-17 |
| 评审人 | 成员1 王佳滢（M1 owner，互审配对 M1↔M2） |
| 被评审 | `pull/9`，分支 `fix/m2-type-hint-coverage` @ `b679203`，基线 `4dc437a` |
| 来源 | 修的是 issue `#8` 与 [PR1-M2-评审.md](PR1-M2-评审.md) 里的第 1、2 条 |
| 结论 | **通过，可以合并**（用 Create a merge commit，不要 squash） |

## 实测验证

对 `pallets/jinja` 抽样 33 个生产源码文件，分别跑 `origin/main`（未修）与 `b679203`（已修）：

| 版本 | 找到的函数定义 | 条件定义漏掉 | 被判「注解不完整」 |
|---|---|---|---|
| `origin/main` | 732 / 759 | 27 | **555（75.8%）** |
| `fix/m2-type-hint-coverage` | **759 / 759** | **0** | **22（2.9%）** |

两条缺陷都归零。测试与 CI：

- 本地 Python 3.12.14：`163 passed, 2 skipped`
- GitHub Actions run #10（`b679203`）：`completed / success`，含覆盖率门禁
- 与 main 试合并：无冲突（0 个冲突标记）

## 一处他改得比我的建议更好

我给的第 1 条修法是按参数名剔除：`positional[0].arg in ("self","cls")`。
他改成**先判断是不是方法**（`isinstance(parent, ast.ClassDef)`），再决定要不要剔除首参，
并写明了理由：模块级函数里叫 `self` 的是普通参数，不该豁免。

这个判断是对的，我的写法会更糟。实测确认：

```
def mod(self, x: int) -> int     # 模块级，参数恰好叫 self
  → coverage 0.667，仍计入分母     ✓ 符合预期，我的原方案会错误豁免它
```

而且他补了 `test_plain_self_without_annotations_not_confused_with_classmethod` 把这个边界钉住
——这条测试我没想到了。

## 残留一处（不阻塞合并，建议记进 #4 或新开 issue）

`is_method` 只看**直接父节点**是不是 `ClassDef`，所以写在类体条件分支里的方法仍会被误罚：

```python
class A:
    if True:
        def cond(self, x: int) -> int: ...
# 实测 coverage = 0.667，self 仍被计入 —— 父节点是 ast.If 而不是 ast.ClassDef
```

出现频率低（jinja 抽样里为 0 例），不值得现在改，但 `analyze_module` 的 docstring 应当写明
"按直接父类判定方法身份，类体内条件定义除外"，避免以后有人照着它推理。

## 合并注意事项

1. **选 Create a merge commit**。squash 会把这次的 1 个提交 + 之前 PR 的多个提交压平，
   而课程正是按提交记录衡量工作量。
2. 他的分支基线是 `4dc437a`，main 已经到 `6023ec1`（多了我对 #8 的复测数据）。
   合并本身无冲突，但合并后建议 `git pull --rebase` 确认拿到最新文档。
3. 第 3 条发现（`CandidateFunction` 尚未产出）不在本 PR 范围，继续跟 **#5**。
4. 合并由他自己点，不需要我代劳。
