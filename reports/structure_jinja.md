# M2 程序结构分析 —— pallets/jinja 实测结果

```bash
python -m evominer.mining --db data/evidence.db commits --project jinja --repo data/repos/jinja
python -c "from evominer.store import EvidenceStore; from evominer.structure.ranking import rank; s=EvidenceStore(); rows=rank(s, 'pallets/jinja', 'data/repos/jinja'); print(len(rows))"
```

| 指标 | 值 |
|---|---|
| 候选函数总数 | 778 |
| 覆盖生产源码文件数 | 23 |
| 命中缺陷模式的函数数 | 24 |
| 最高分 | 41.2 |
| rank 耗时 | 8.12s |

**缺陷模式命中分布（按函数去重）**

| 规则 | 命中函数数 |
|---|---|
| `except-pass` | 16 |
| `unchecked-index` | 8 |

**Top 15 候选函数（按 score 降序）**

| # | score | 函数 | 文件:行 | 圈复杂度 | 嵌套深度 | 类型注解完整 | 模式命中 |
|---|---|---|---|---|---|---|---|
| 1 | 41.2 | `tokeniter` | `src/jinja2/lexer.py:669` | 44 | 9 | 是 | — |
| 2 | 34.35 | `urlize` | `src/jinja2/utils.py:230` | 25 | 7 | 是 | — |
| 3 | 30.0 | `visit_For` | `src/jinja2/compiler.py:1175` | 30 | 2 | 是 | — |
| 4 | 29.38 | `call` | `src/jinja2/runtime.py:263` | 10 | 3 | 否 | — |
| 5 | 28.16 | `is_internal_attribute` | `src/jinja2/sandbox.py:115` | 17 | 8 | 是 | — |
| 6 | 28.09 | `wrap` | `src/jinja2/lexer.py:615` | 15 | 11 | 是 | — |
| 7 | 26.66 | `parse` | `src/jinja2/ext.py:335` | 25 | 3 | 是 | — |
| 8 | 22.25 | `visit_Output` | `src/jinja2/compiler.py:1497` | 19 | 3 | 是 | — |
| 9 | 22.25 | `visit_Template` | `src/jinja2/compiler.py:825` | 19 | 3 | 是 | — |
| 10 | 22.05 | `_parse_block` | `src/jinja2/ext.py:460` | 11 | 7 | 是 | — |
| 11 | 21.62 | `parse_primary` | `src/jinja2/parser.py:639` | 12 | 6 | 是 | — |
| 12 | 21.38 | `pop_assign_tracking` | `src/jinja2/compiler.py:780` | 18 | 3 | 是 | — |
| 13 | 21.38 | `__init__` | `src/jinja2/runtime.py:665` | 3 | 2 | 否 | — |
| 14 | 20.75 | `subparse` | `src/jinja2/parser.py:990` | 11 | 6 | 是 | — |
| 15 | 20.5 | `signature` | `src/jinja2/compiler.py:477` | 17 | 3 | 是 | — |

**命中缺陷模式的函数（全部）**

| 函数 | 文件:行 | score | 命中规则 |
|---|---|---|---|
| `getitem` | `src/jinja2/sandbox.py:288` | 20.5 | except-pass |
| `iter_fields` | `src/jinja2/nodes.py:147` | 19.71 | except-pass |
| `getitem` | `src/jinja2/environment.py:467` | 18.12 | except-pass |
| `sync_do_join` | `src/jinja2/filters.py:580` | 18.0 | unchecked-index |
| `_fail_ut_eof` | `src/jinja2/parser.py:90` | 16.9 | unchecked-index |
| `select_template` | `src/jinja2/environment.py:1018` | 16.12 | except-pass |
| `__getitem__` | `src/jinja2/utils.py:508` | 14.23 | except-pass |
| `__init__` | `src/jinja2/exceptions.py:65` | 14.15 | unchecked-index |
| `getattr` | `src/jinja2/sandbox.py:312` | 13.55 | except-pass |
| `__str__` | `src/jinja2/exceptions.py:108` | 13.28 | except-pass |
| `blockvisit` | `src/jinja2/compiler.py:440` | 12.62 | except-pass |
| `find_undeclared` | `src/jinja2/compiler.py:142` | 12.62 | except-pass |
| `get_source` | `src/jinja2/loaders.py:577` | 12.04 | except-pass |
| `load` | `src/jinja2/loaders.py:588` | 12.04 | except-pass |
| `clear` | `src/jinja2/bccache.py:313` | 11.57 | except-pass |
| `__delitem__` | `src/jinja2/utils.py:543` | 11.53 | except-pass |
| `generic_visit` | `src/jinja2/optimizer.py:31` | 11.45 | except-pass |
| `getattr` | `src/jinja2/environment.py:484` | 10.75 | except-pass |
| `sort_func` | `src/jinja2/filters.py:374` | 9.88 | unchecked-index |
| `remove_silent` | `src/jinja2/bccache.py:288` | 9.05 | except-pass |
| `_from_namespace` | `src/jinja2/environment.py:1245` | 7.12 | unchecked-index |
| `__init__` | `src/jinja2/utils.py:749` | 6.99 | unchecked-index |
| `is_async` | `src/jinja2/async_utils.py:22` | 5.04 | unchecked-index |
| `is_async` | `src/jinja2/async_utils.py:27` | 5.04 | unchecked-index |

**候选函数最多的文件 Top 10**

| 文件 | 候选函数数 |
|---|---|
| `src/jinja2/compiler.py` | 118 |
| `src/jinja2/filters.py` | 85 |
| `src/jinja2/runtime.py` | 82 |
| `src/jinja2/environment.py` | 73 |
| `src/jinja2/parser.py` | 58 |
| `src/jinja2/utils.py` | 52 |
| `src/jinja2/nodes.py` | 48 |
| `src/jinja2/ext.py` | 41 |
| `src/jinja2/idtracking.py` | 40 |
| `src/jinja2/lexer.py` | 33 |
