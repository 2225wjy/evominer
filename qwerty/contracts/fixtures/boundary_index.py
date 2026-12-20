"""夹具 F1：边界条件缺失。"""


def nth_item(values: list[int], index: int) -> int:
    """返回指定下标的元素。

    index must be non-negative.
    """
    # 契约只限制下标非负，没有覆盖空列表与上界；values[index] 会抛 IndexError。
    return values[index]
