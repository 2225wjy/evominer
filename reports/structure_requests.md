# M2 程序结构分析 —— psf/requests 实测结果

```bash
python -m evominer.mining --db data/evidence.db commits --project requests --repo data/repos/requests
python -c "from evominer.store import EvidenceStore; from evominer.structure.ranking import rank; s=EvidenceStore(); rows=rank(s, 'psf/requests', 'data/repos/requests'); print(len(rows))"
```

| 指标 | 值 |
|---|---|
| 候选函数总数 | 268 |
| 覆盖生产源码文件数 | 16 |
| 命中缺陷模式的函数数 | 10 |
| 最高分 | 28.68 |
| rank 耗时 | 3.21s |

**缺陷模式命中分布（按函数去重）**

| 规则 | 命中函数数 |
|---|---|
| `except-pass` | 5 |
| `unchecked-index` | 5 |

**Top 15 候选函数（按 score 降序）**

| # | score | 函数 | 文件:行 | 圈复杂度 | 嵌套深度 | 类型注解完整 | 模式命中 |
|---|---|---|---|---|---|---|---|
| 1 | 28.68 | `super_len` | `src/requests/utils.py:160` | 16 | 5 | 是 | except-pass |
| 2 | 25.88 | `_encode_files` | `src/requests/models.py:183` | 21 | 4 | 是 | — |
| 3 | 25.17 | `should_bypass_proxies` | `src/requests/utils.py:810` | 19 | 5 | 是 | — |
| 4 | 25.05 | `get_netrc_auth` | `src/requests/utils.py:231` | 16 | 3 | 是 | except-pass |
| 5 | 24.12 | `prepare_body` | `src/requests/models.py:576` | 19 | 4 | 是 | — |
| 6 | 22.59 | `_implementation` | `src/requests/help.py:35` | 6 | 4 | 否 | — |
| 7 | 22.28 | `send` | `src/requests/adapters.py:634` | 19 | 4 | 是 | — |
| 8 | 21.86 | `build_digest_header` | `src/requests/auth.py:157` | 19 | 4 | 是 | — |
| 9 | 20.88 | `_encode_params` | `src/requests/models.py:151` | 11 | 6 | 是 | — |
| 10 | 20.72 | `_init` | `src/requests/status_codes.py:109` | 6 | 3 | 否 | — |
| 11 | 20.54 | `cert_verify` | `src/requests/adapters.py:307` | 14 | 2 | 是 | unchecked-index |
| 12 | 19.5 | `prepare_url` | `src/requests/models.py:483` | 18 | 2 | 是 | — |
| 13 | 18.94 | `send` | `src/requests/sessions.py:752` | 11 | 2 | 是 | except-pass |
| 14 | 18.88 | `json` | `src/requests/models.py:1091` | 8 | 3 | 是 | except-pass |
| 15 | 18.1 | `resolve_redirects` | `src/requests/sessions.py:186` | 15 | 3 | 是 | — |

**命中缺陷模式的函数（全部）**

| 函数 | 文件:行 | score | 命中规则 |
|---|---|---|---|
| `super_len` | `src/requests/utils.py:160` | 28.68 | except-pass |
| `get_netrc_auth` | `src/requests/utils.py:231` | 25.05 | except-pass |
| `cert_verify` | `src/requests/adapters.py:307` | 20.54 | unchecked-index |
| `send` | `src/requests/sessions.py:752` | 18.94 | except-pass |
| `json` | `src/requests/models.py:1091` | 18.88 | except-pass |
| `cookiejar_from_dict` | `src/requests/cookies.py:579` | 16.28 | unchecked-index |
| `select_proxy` | `src/requests/utils.py:885` | 13.91 | unchecked-index |
| `unquote_header_value` | `src/requests/utils.py:475` | 13.91 | unchecked-index |
| `_resolve_char_detection` | `src/requests/compat.py:36` | 12.24 | except-pass |
| `prepare_hooks` | `src/requests/models.py:722` | 10.75 | unchecked-index |

**候选函数最多的文件 Top 10**

| 文件 | 候选函数数 |
|---|---|
| `src/requests/models.py` | 52 |
| `src/requests/cookies.py` | 52 |
| `src/requests/utils.py` | 47 |
| `src/requests/sessions.py` | 29 |
| `src/requests/auth.py` | 24 |
| `src/requests/adapters.py` | 20 |
| `src/requests/structures.py` | 17 |
| `src/requests/api.py` | 8 |
| `src/requests/_types.py` | 4 |
| `src/requests/help.py` | 3 |
