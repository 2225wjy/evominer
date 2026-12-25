# hunt 结果假阳性分诊

生成于 2026-12-25 15:11 +0800 · Python 3.12.14 · 数据源 `data/evidence.db` 的 `finding` 表
复现命令：`python scripts/triage_findings.py`（会实跑每条反例，约 20 秒）

## 结论

19 条 finding 全部被 hunt 标为 `real_bug / medium`，逐条实跑反例并核对被检函数源码后，**可提交上游的真 bug：0 条**。

| 分类 | 条数 | 含义 |
|---|---|---|
| 垃圾输入 | 8 | crosshair 自由生成含 `\x00` 的字符串，属无意义输入 |
| 设计如此 | 3 | 被检函数自身显式 `raise` 该异常，抛异常是它的正常语义 |
| 私有函数 | 2 | 前导下划线，非公开 API，调用方越界不构成上游缺陷 |
| 待人工复核 | 6 | 自动规则未命中，需人工判断 |

按项目：pallets/jinja 12 条、psf/requests 7 条

## 根因（报告 §6.5 应引用）

假阳性集中于三点，都是方法层面的，不是实现 bug：

1. **Python 的主流错误信号方式是抛异常，而 `@ensure` 只约束返回值。**
   校验型函数（如 `requests.utils.check_header_validity`，注解 `-> None`，   靠抛 `InvalidHeader` 表达"不合法"）在合法调用下也会因异常被判为契约违反。
2. **符号执行对入参不加现实约束。** 自由生成的字符串里出现 `\x00`、   自由生成的下标越界、自由生成的类型不匹配，这些输入在真实调用点不会出现。
3. **`verdict` 判定没有区分"函数对非法输入抛异常"与"函数对合法输入行为错误"。**
   这是 M3 下一步最该改的地方：给契约补 `@requires` 收窄入参域，   并在 verdict 里把"被检函数自身 raise 的异常类型"排除出 real_bug。

## 逐条明细

> 「注入契约」一列已剥去注入别名前缀以便阅读。逐字原文保存在
> `reports/repro/findings_2026-12-25.json` 的 `contract_src` 字段中，其中 2026-12-25
> 那次运行的记录仍带当时的别名 `_qwerty_icontract`（代码中现已改名 `_evominer_icontract`）。
> 那是实验记录，不随重命名改写——改了就无法与实际注入过的源码副本对应。

| # | 项目 | 函数 | 注入契约 | 实跑异常 | 分类 |
|---|---|---|---|---|---|
| 1 | jinja | `do_filesizeformat` | `@ensure(lambda result: isinstance(result, str))` | `ValueError` | 垃圾输入 |
| 2 | jinja | `split_template_path` | `@ensure(lambda result: isinstance(result, list))` | `TemplateNotFound` | 设计如此 |
| 3 | jinja | `get_template_locals` | `@ensure(lambda result: isinstance(result, dict))` | `AttributeError` | 待人工复核 |
| 4 | jinja | `fake_traceback` | `@require(lambda filename: isinstance(filename, str))` | `ValueError` | 垃圾输入 |
| 5 | jinja | `rewrite_traceback_stack` | `@require(lambda source: (source is None or isinstance(source, str)))` | `AttributeError` | 待人工复核 |
| 6 | jinja | `args_as_const` | `@ensure(lambda result: isinstance(result, tuple))` | `AttributeError` | 待人工复核 |
| 7 | jinja | `import_string` | `@require(lambda import_name: isinstance(import_name, str))` | `ModuleNotFoundError` | 垃圾输入 |
| 8 | jinja | `url_quote` | `@ensure(lambda result: isinstance(result, str))` | `ValueError` | 垃圾输入 |
| 9 | jinja | `_prepare_attribute_parts` | `@ensure(lambda result: isinstance(result, list))` | `ValueError` | 私有函数 |
| 10 | jinja | `_get_zipimporter_files` | `@ensure(lambda result: isinstance(result, dict))` | `TypeError` | 设计如此 |
| 11 | jinja | `__getattr__` | `@require(lambda name: isinstance(name, str))` | `AttributeError` | 设计如此 |
| 12 | jinja | `test_divisibleby` | `@ensure(lambda result: isinstance(result, bool))` | `ZeroDivisionError` | 待人工复核 |
| 13 | requests | `_validate_header_part` | `@ensure(lambda result: result is None)` | `IndexError` | 垃圾输入 |
| 14 | requests | `check_compatibility` | `@ensure(lambda result: result is None)` | `ValueError` | 垃圾输入 |
| 15 | requests | `prepend_scheme_if_needed` | `@ensure(lambda result: isinstance(result, str))` | `LocationParseError` | 垃圾输入 |
| 16 | requests | `_basic_auth_str` | `@ensure(lambda result: isinstance(result, str))` | `UnicodeEncodeError` | 私有函数 |
| 17 | requests | `is_ipv4_address` | `@ensure(lambda result: isinstance(result, bool))` | `ValueError` | 垃圾输入 |
| 18 | requests | `check_header_validity` | `@ensure(lambda result: result is None)` | `InvalidHeader` | 待人工复核 |
| 19 | requests | `dotted_netmask` | `@ensure(lambda result: isinstance(result, str))` | `error` | 待人工复核 |

## 附：flask 的结果不可用

flask 389 个候选里 **240 个是 `execution_error`、149 个 `no_contracts`，整轮只花 49.5 秒**（jinja 778 个候选花了 415.5 秒）。原因是分析环境里根本没装 flask：`flask`/`werkzeug`/`itsdangerous`/`click`/`blinker` 全部 import 失败，crosshair 连模块都加载不了。jinja 能跑是因为 `jinja2` 恰好是本项目 venv 的间接依赖，requests 能跑是因为它在 `requirements.txt` 里。

**因此 flask 那一列不能报成"flask 发现 0 条缺陷"，只能报"flask 未被有效分析"。**
要补数据，需为每个目标项目建独立 venv 并安装其运行依赖，再重跑 hunt——这也说明 M3 缺一个前置检查：候选函数所在模块 import 失败时应当跳过并单独计数，而不是记成 `execution_error` 混进分母。
