"""M4 质量保障与实证报告子系统。负责人：成员4。

当前导出：
- 分析能力度量（``reach.py``，issue #20）：符号执行触达函数数与触达行占比；
- 关系代数分析层（``algebra.py``，issue #21）：基于 coddpiece 的 churn/finding
  选择-投影-连接与分组查询。

口径见各模块 docstring，报告与 notebook 引用同一份定义。
"""

from .algebra import (
    ChurnBucket,
    ChurnDensityReport,
    FileChurn,
    QualityAlgebra,
    VerdictGroup,
    churn_finding_density,
    file_churn_table,
    verdict_summary,
)
from .reach import REACHED_STATUSES, ReachError, ReachReport, measure_reach

__all__ = [
    "ChurnBucket",
    "ChurnDensityReport",
    "FileChurn",
    "QualityAlgebra",
    "REACHED_STATUSES",
    "ReachError",
    "ReachReport",
    "VerdictGroup",
    "churn_finding_density",
    "file_churn_table",
    "measure_reach",
    "verdict_summary",
]
