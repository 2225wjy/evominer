"""`score` 权重公式（接口约定待议点 1，成员2 提案）。

M3 按 score 降序消耗符号执行预算，所以这个分数决定谁先被查。公式分两段：

1. **静态风险**（0–100）：圈复杂度、嵌套深度、类型注解缺失、缺陷模式命中。
   各项先各自归一到 0–1 再加权，权重之和为 1，避免某一项的量纲主导结果。
2. **动态与演化系数**（乘数）：``executed_at_runtime`` 为假时乘 0.5 —— 没被执行
   到的函数即使静态指标难看，也多半是死代码，不值得优先花符号执行预算；
   churn 权重来自 M1 的 ``hotspots()``，用 ``log1p`` 压缩长尾，避免单个巨型
   重构提交把某个文件的分数顶到天上。

设计取舍（写进报告 4.2 的理由）：
- 静态风险上限 100 而不是 1，是为了让 score 在数据库里可读、可直接排序比较。
- 乘数而不是加法项，是因为"是否被执行到"是准入性质的判断，不是风险维度之一。
- 权重放在 ``WEIGHTS`` 字典里且集中在此文件，便于成员1 用真实 churn 分布校准。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .metrics import FunctionMetrics

__all__ = ["WEIGHTS", "ScoreBreakdown", "score_function", "blend_churn"]

#: 静态风险各分项权重，总和为 1.0。数值为初始提案，待成员1 校准。
WEIGHTS: dict[str, float] = {
    "cyclomatic": 0.35,
    "depth": 0.20,
    "type_hints": 0.20,
    "patterns": 0.25,
}

#: 归一化用的上限常数。cyclomatic 超过 30 的函数极少，超过即按 1.0 封顶。
CYCLOMATIC_CAP = 30
DEPTH_CAP = 8

#: 未被执行到的函数的降权系数。
UNEXECUTED_FACTOR = 0.5


@dataclass(frozen=True)
class ScoreBreakdown:
    """一次打分的中间结果，供 notebook 出图与调参用。"""

    static: float
    churn_factor: float
    runtime_factor: float
    final: float


def score_function(
    m: FunctionMetrics,
    *,
    pattern_hits: tuple[str, ...] = (),
    churn: int = 0,
    executed_at_runtime: bool = False,
) -> ScoreBreakdown:
    """给单个函数打分。churn 为该函数所在文件的 churn 行数。"""
    static = (
        WEIGHTS["cyclomatic"] * min(m.cyclomatic / CYCLOMATIC_CAP, 1.0)
        + WEIGHTS["depth"] * min(m.max_depth / DEPTH_CAP, 1.0)
        + WEIGHTS["type_hints"] * (0.0 if m.has_type_hints else 1.0)
        + WEIGHTS["patterns"] * min(len(pattern_hits) / 3.0, 1.0)
    ) * 100.0

    churn_factor = blend_churn(churn)
    runtime_factor = 1.0 if executed_at_runtime else UNEXECUTED_FACTOR
    return ScoreBreakdown(
        static=round(static, 2),
        churn_factor=churn_factor,
        runtime_factor=runtime_factor,
        final=round(static * churn_factor * runtime_factor, 2),
    )


def blend_churn(churn: int) -> float:
    """把文件 churn 映射到 0.5–1.5 的乘数，log 压缩长尾。

    churn=0 → 0.5（几乎没改动过的文件，风险打折）
    churn=100 → 1.0（中位规模）
    churn→∞ → 1.5 封顶
    """
    if churn <= 0:
        return 0.5
    return round(min(0.5 + math.log1p(churn) / (2.0 * math.log1p(100.0)), 1.5), 3)
