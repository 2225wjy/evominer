# M2 动态验证（pysnooper）—— pallets/jinja 触达率

复现（约 2 分钟）：

```python
from evominer.structure.runtime import trace_pytest, apply_trace, execution_stats
from evominer.store import EvidenceStore
jinja = 'data/repos/jinja'
res = trace_pytest(jinja, depth=60)   # pysnooper 逐帧追踪 pytest 全套
with EvidenceStore('data/evidence.db') as store:
    rows = apply_trace(store, 'pallets/jinja', jinja, res)
    print(execution_stats(store, 'pallets/jinja'))
```

| 指标 | 值 |
|---|---|
| 候选函数总数 | 778 |
| 被执行到的候选函数数 | 545 |
| 触达率 | 70.05% |
| 未触达（保留 0.5 降权因子） | 233 |
| jinja pytest 套件 | 910 passed, 1 failed（pysnooper 内部 IndexError，工具限制）|
| 追踪耗时 | 117.1s |

## 触达函数 Top 15（按重算后的 score 降序）

| # | score | 函数 | 文件:行 | 圈复杂度 | 类型注解完整 | 模式命中 |
|---|---|---|---|---|---|---|
| 1 | 82.39 | `tokeniter` | `src/jinja2/lexer.py:669` | 44 | 是 | — |
| 2 | 68.69 | `urlize` | `src/jinja2/utils.py:230` | 25 | 是 | — |
| 3 | 60.0 | `visit_For` | `src/jinja2/compiler.py:1175` | 30 | 是 | — |
| 4 | 58.75 | `call` | `src/jinja2/runtime.py:263` | 10 | 否 | — |
| 5 | 56.32 | `is_internal_attribute` | `src/jinja2/sandbox.py:115` | 17 | 是 | — |
| 6 | 56.17 | `wrap` | `src/jinja2/lexer.py:615` | 15 | 是 | — |
| 7 | 44.5 | `visit_Output` | `src/jinja2/compiler.py:1497` | 19 | 是 | — |
| 8 | 44.5 | `visit_Template` | `src/jinja2/compiler.py:825` | 19 | 是 | — |
| 9 | 44.1 | `_parse_block` | `src/jinja2/ext.py:460` | 11 | 是 | — |
| 10 | 43.24 | `parse_primary` | `src/jinja2/parser.py:639` | 12 | 是 | — |
| 11 | 42.75 | `pop_assign_tracking` | `src/jinja2/compiler.py:780` | 18 | 是 | — |
| 12 | 42.75 | `__init__` | `src/jinja2/runtime.py:665` | 3 | 否 | — |
| 13 | 41.5 | `subparse` | `src/jinja2/parser.py:990` | 11 | 是 | — |
| 14 | 41.01 | `getitem` | `src/jinja2/sandbox.py:288` | 7 | 是 | except-pass |
| 15 | 41.0 | `signature` | `src/jinja2/compiler.py:477` | 17 | 是 | — |

说明：`apply_trace` 以执行集合重跑 `rank()` 后，触达函数 `executed_at_runtime=True` 拿 1.0 运行时因子（score 约为未触达时的 2 倍），未触达保持 0.5 降权因子。
