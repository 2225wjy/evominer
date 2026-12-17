# 协作规范

课程评分原文：*"团队协作和工作量都通过提交信息来衡量"*，平时成绩 30 分参考 GitHub 仓库提交情况。
本文件不是形式主义，是得分点，请全组遵守。

## 分支

- `main` 受保护，只接受 PR 合并，禁止直接 push。
- 每人一条长期功能分支：
  - `feat/m1-evolution`（成员1）
  - `feat/m2-structure`（成员2）
  - `feat/m3-contracts`（成员3）
  - `feat/m4-quality`（成员4）

## Commit message

```
<type>(<module>): <祈使句描述，不超过 50 字>

<可选正文：为什么这么做、有什么权衡>

Refs #<issue 编号>
```

- `type` ∈ `feat` `fix` `test` `docs` `refactor` `perf` `chore`
- `module` ∈ `mining` `structure` `contracts` `quality` `ci` `docs`

示例：

```
feat(mining): 用 bs4 补齐 issue 正文代码块语言统计

GitHub API 不返回渲染后的代码块语言分布，改为解析 HTML。
Refs #14
```

## 提交节奏（硬性）

- 每人每天 ≥1 commit；12/20 起每人累计 ≥25 commit。
- 禁止最后一天提交单个巨型 commit —— 这会让该成员的平时分有归零风险。
- 单个 commit 只解决一件事：可运行、自带测试。

## PR 与评审

互审配对：**成员1 ↔ 成员2**，**成员3 ↔ 成员4**。

- PR 必须由 reviewer 批准才能合并，review 意见留在 PR 评论中（这是协作的直接证据）。
- PR 描述包含：改动动机、测试方式、遗留风险。
- 每个模块至少开 6 个 issue，commit 用 `Refs #N` 关联。

## 跨模块改动

- `data/qwerty.db` 的 schema 与三个数据类（`CommitFact` / `CandidateFunction` / `Qwerty`）在 12/19 前冻结，
  之后任何改动必须走 PR 并在 issue 中通知全组。
- 只改自己模块目录；需要动别人模块时先在 issue 里协商。
- `requirements.txt` 由成员1 唯一维护。

## 冲突预防

- 每天开工前 `git pull --rebase origin feat/mX-...`。
- 不要提交 `data/`、`htmlcov/`、`.coverage`、`contracts_out/`（已在 `.gitignore` 中）。
- 需要提交的示例数据放 `data/samples/` 并在 PR 里说明来源。
