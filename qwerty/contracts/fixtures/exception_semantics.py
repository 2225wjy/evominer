"""夹具 F3：合法前置条件下触发异常语义缺陷。"""


def decay_ratio(value: int, count: int) -> float:
    """返回衰减后的比率。

    count must be positive.
    """
    # 自然语言契约允许 count=1，但实现用 count-1 作分母，必然除零。
    return value / (count - 1)
