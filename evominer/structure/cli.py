"""M2 命令行入口：``python -m evominer.structure <子命令>``。

与 M1 的 ``python -m evominer.mining`` 对齐：

- ``rank``  —— 扫描仓库生产 .py 源码，产出 ``CandidateFunction`` 并写入
  ``candidate_function`` 表，打印前 10 个候选；
- ``trace`` —— 用 pysnooper 追踪目标项目 pytest 测试套件，写回
  ``executed_at_runtime`` 并打印触达率。
"""

from __future__ import annotations

import argparse

from ..store import EvidenceStore
from .ranking import rank
from .runtime import apply_trace, execution_stats, trace_pytest

__all__ = ["build_parser", "main"]

DEFAULT_DB = "data/evidence.db"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evominer.structure",
        description="EvoMiner M2 程序结构分析子系统",
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="存证库路径（默认 data/evidence.db）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_rank = sub.add_parser(
        "rank",
        help="扫描仓库生产 .py 源码，产出 CandidateFunction 并写入 candidate_function 表",
    )
    p_rank.add_argument("--project", required=True, help="项目名，如 pallets/jinja")
    p_rank.add_argument("--repo", required=True, help="目标项目源码目录")
    p_rank.add_argument("--top-n", type=int, default=None, help="只保留前 N 个候选")

    p_trace = sub.add_parser(
        "trace",
        help="pysnooper 追踪目标测试套件，写回 executed_at_runtime 并打印触达率",
    )
    p_trace.add_argument("--project", required=True, help="项目名")
    p_trace.add_argument("--repo", required=True, help="目标项目源码目录")
    p_trace.add_argument("--depth", type=int, default=60, help="pysnooper 追踪深度")
    p_trace.add_argument("pytest_args", nargs=argparse.REMAINDER, help="透传给 pytest 的额外参数")

    return parser


def cmd_rank(args: argparse.Namespace) -> int:
    with EvidenceStore(args.db) as store:
        rows = rank(store, args.project, args.repo, top_n=args.top_n)
    print(f"{args.project}: 写入 {len(rows)} 个候选函数 -> {args.db}")
    for r in rows[:10]:
        print(f"  {r.score:6.2f}  {r.path}:{r.lineno}  {r.func_name}")
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    res = trace_pytest(args.repo, *args.pytest_args, depth=args.depth)
    with EvidenceStore(args.db) as store:
        apply_trace(store, args.project, args.repo, res)
        stats = execution_stats(store, args.project)
    print(f"{args.project}: 触达率 {stats['rate']:.2%} ({stats['executed']}/{stats['total']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "rank":
        return cmd_rank(args)
    if args.command == "trace":
        return cmd_trace(args)
    parser.print_help()
    return 2
