"""M4 质量保障与实证报告子系统。负责人：成员4。

当前导出分析能力度量（``reach.py``，issue #20）：符号执行触达函数数与触达行
占比，口径见模块 docstring，报告 5.x 节与 notebook 引用同一份定义。
"""

from .reach import REACHED_STATUSES, ReachError, ReachReport, measure_reach

__all__ = [
    "REACHED_STATUSES",
    "ReachError",
    "ReachReport",
    "measure_reach",
]
