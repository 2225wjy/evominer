# M2 程序结构分析 —— pallets/flask 实测结果

```bash
python -m evominer.mining --db data/evidence.db commits --project flask --repo data/repos/flask
python -c "from evominer.store import EvidenceStore; from evominer.structure.ranking import rank; s=EvidenceStore(); rows=rank(s, 'pallets/flask', 'data/repos/flask'); print(len(rows))"
```

| 指标 | 值 |
|---|---|
| 候选函数总数 | 389 |
| 覆盖生产源码文件数 | 20 |
| 命中缺陷模式的函数数 | 19 |
| 最高分 | 26.28 |
| rank 耗时 | 3.83s |

**缺陷模式命中分布（按函数去重）**

| 规则 | 命中函数数 |
|---|---|
| `unchecked-index` | 15 |
| `except-pass` | 3 |
| `bare-except` | 1 |

**Top 15 候选函数（按 score 降序）**

| # | score | 函数 | 文件:行 | 圈复杂度 | 嵌套深度 | 类型注解完整 | 模式命中 |
|---|---|---|---|---|---|---|---|
| 1 | 26.28 | `register` | `src/flask/sansio/blueprints.py:273` | 23 | 4 | 是 | — |
| 2 | 24.99 | `routes_command` | `src/flask/cli.py:1060` | 18 | 2 | 是 | except-pass |
| 3 | 23.38 | `make_response` | `src/flask/app.py:1267` | 16 | 5 | 是 | — |
| 4 | 19.38 | `__init__` | `src/flask/sansio/blueprints.py:174` | 4 | 1 | 否 | — |
| 5 | 18.62 | `__init__` | `src/flask/app.py:308` | 2 | 1 | 否 | — |
| 6 | 17.47 | `find_best_app` | `src/flask/cli.py:41` | 12 | 4 | 是 | — |
| 7 | 17.4 | `__init__` | `src/flask/sansio/scaffold.py:75` | 2 | 1 | 否 | — |
| 8 | 17.35 | `find_app_by_string` | `src/flask/cli.py:120` | 14 | 3 | 是 | — |
| 9 | 17.0 | `url_for` | `src/flask/app.py:1145` | 13 | 3 | 是 | — |
| 10 | 16.5 | `load_dotenv` | `src/flask/cli.py:698` | 13 | 3 | 是 | — |
| 11 | 16.12 | `wsgi_app` | `src/flask/app.py:1627` | 7 | 2 | 是 | bare-except |
| 12 | 15.82 | `open` | `src/flask/testing.py:204` | 7 | 3 | 是 | unchecked-index |
| 13 | 15.71 | `from_prefixed_env` | `src/flask/config.py:126` | 7 | 3 | 是 | except-pass |
| 14 | 14.5 | `preprocess_request` | `src/flask/app.py:1409` | 8 | 4 | 是 | — |
| 15 | 14.25 | `run` | `src/flask/app.py:641` | 12 | 2 | 是 | — |

**命中缺陷模式的函数（全部）**

| 函数 | 文件:行 | score | 命中规则 |
|---|---|---|---|
| `routes_command` | `src/flask/cli.py:1060` | 24.99 | except-pass |
| `wsgi_app` | `src/flask/app.py:1627` | 16.12 | bare-except |
| `open` | `src/flask/testing.py:204` | 15.82 | unchecked-index |
| `from_prefixed_env` | `src/flask/config.py:126` | 15.71 | except-pass |
| `shell_command` | `src/flask/cli.py:1000` | 13.95 | except-pass |
| `wrapper` | `src/flask/app.py:97` | 12.62 | unchecked-index |
| `__init__` | `src/flask/cli.py:563` | 12.13 | unchecked-index |
| `from_mapping` | `src/flask/config.py:304` | 11.78 | unchecked-index |
| `from_object` | `src/flask/config.py:218` | 11.78 | unchecked-index |
| `wrapper` | `src/flask/app.py:85` | 10.75 | unchecked-index |
| `make_context` | `src/flask/cli.py:657` | 10.43 | unchecked-index |
| `extend` | `src/flask/sansio/blueprints.py:380` | 10.23 | unchecked-index |
| `_prepare_send_file_kwargs` | `src/flask/helpers.py:402` | 9.67 | unchecked-index |
| `invoke` | `src/flask/testing.py:275` | 9.45 | unchecked-index |
| `__init__` | `src/flask/templating.py:42` | 8.35 | unchecked-index |
| `add_url_rule` | `src/flask/sansio/app.py:606` | 7.12 | unchecked-index |
| `permanent` | `src/flask/sessions.py:33` | 6.44 | unchecked-index |
| `to_json` | `src/flask/json/tag.py:110` | 6.08 | unchecked-index |
| `to_python` | `src/flask/json/tag.py:114` | 6.08 | unchecked-index |

**候选函数最多的文件 Top 10**

| 文件 | 候选函数数 |
|---|---|
| `src/flask/sansio/blueprints.py` | 40 |
| `src/flask/app.py` | 40 |
| `src/flask/sansio/app.py` | 39 |
| `src/flask/cli.py` | 36 |
| `src/flask/sansio/scaffold.py` | 36 |
| `src/flask/json/tag.py` | 34 |
| `src/flask/ctx.py` | 28 |
| `src/flask/helpers.py` | 23 |
| `src/flask/sessions.py` | 22 |
| `src/flask/templating.py` | 15 |
