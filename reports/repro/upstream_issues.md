# M3 上游 issue 清单与提交规范

## 当前状态

**真实开源项目已提交上游 issue：0 条。**

仓库内现有三枚缺陷是人工构造的回归夹具（见 [`known_defects.md`](known_defects.md)），只证明平台能按预期检出已知缺陷，不属于 `pallets/flask`、`psf/requests`、`pallets/jinja` 等真实项目，不得冒充上游发现。当前不虚报真 bug 数量；后续若 `hunt` 在真实项目得到高可信候选，按下面清单人工复核后再决定是否对外提交。

## 提交前准入清单

- [ ] `Finding.verdict == "real_bug"`，人工排除 `bad_contract`、`tool_limitation` 与 `duplicate`；
- [ ] 在目标项目独立的干净虚拟环境复现，记录项目版本 tag/commit、Python/依赖版本、操作系统；
- [ ] 反例脚本不超过 10 行，去除与触发缺陷无关的参数；能直接运行并明确展示期望与实际差异；
- [ ] 核对文档、类型注解与维护者约定，确认不是契约写错、测试环境问题或未定义行为；
- [ ] 用函数级/仓库级搜索确认不是已知 issue 或重复根因；
- [ ] 保存 `contract_src`、原始 evidence、最小脚本、traceback/退出码与运行日志；
- [ ] 对外发帖前由用户明确确认目标仓库、标题与正文，避免把内部夹具或误报发到上游。

## Issue 标题模板

```text
<函数或模块>: <一句话描述可观察的缺陷，例如 crashes on empty input>
```

## Issue 正文模板

```markdown
### Summary

`<module.function>` 在满足 `<前置条件/文档约束>` 时仍 `<异常或错误结果>`。

### Environment

- Project version / commit: `<tag or full SHA>`
- Python: `<version>`
- Dependency versions: `<json from analysis_run.tool_versions>`
- OS: `<system>`
- EvoMiner run_id: `<run_id>`，finding id: `<id>`，verdict/confidence: `<real_bug / ...>`

### Minimal reproduction

```python
# 直接粘贴 Finding.counterexample 的四行脚本或其自包含最小版本
```

### Expected behavior

明确写出契约来源（类型注解 / assert / docstring evidence）与维护者文档依据。

### Actual behavior

```text
粘贴最小运行的完整异常类型、消息与 traceback 末尾。
```

### Additional context

- 注入契约：`<Finding.contract_src>`
- 最小复现模块 SHA-256：`<脚本第一行中的摘要>`
- 是否已人工确认不是错误契约：是，说明理由：`<...>`
- 是否存在相关 issue/PR：`<链接或未发现>`
```

## 内部候选台账（提交前维护）

| 项目 | commit/tag | 函数 | finding id | verdict/confidence | 人工复核人 | 去重搜索 | 上游 issue | 状态 |
|---|---|---|---|---|---|---|---|---|
| （暂无真实上游候选） | — | — | — | — | — | — | — | — |
