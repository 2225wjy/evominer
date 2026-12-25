"""夹具 F2：返回值违反声明的契约。"""


def status_label(flag: bool) -> str:
    """把布尔状态转成文本标签。"""
    # 返回注解承诺 str，但 False 分支故意返回 int 0。
    return "ok" if flag else 0
