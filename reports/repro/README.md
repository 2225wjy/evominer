# M3 反例与复现材料

本目录保存 M3 契约化符号执行的确定性回归结果和上游 issue 材料规范。

## 文件

- [`known_defects.md`](known_defects.md)：三枚人工构造的已知缺陷夹具的实测报告，供报告第 5/6 章引用；
- [`upstream_issues.md`](upstream_issues.md)：真实开源项目缺陷的上游 issue 清单、准入检查与模板。

## 复现

```powershell
$env:LIBCST_PARSER_TYPE = 'pure'  # 仅本机 libcst 原生扩展受限时需要
.\.venv\Scripts\python.exe -m evominer.contracts.fixture_cli
```

基准入口会在全新的临时仓库和 SQLite 数据库中真实执行：

`类型注解/断言/docstring 模板 → libcst 注入 contracts_out → crosshair → verdict → 最小化 → EvidenceStore → 重新 exec 最小复现`。

注意：`evominer/contracts/fixtures/` 下三个模块是**人工注入缺陷的验证夹具**，不是从上游项目挖出的真实 bug。它们的结果可用于证明流水线有检出能力，但不得提交到任何开源项目 issue tracker。
