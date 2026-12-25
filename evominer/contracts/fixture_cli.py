"""命令行运行 M3 已知缺陷夹具回归：``python -m evominer.contracts.fixture_cli``。"""

from __future__ import annotations

from .benchmarks import render_markdown, run_fixture_suite


def main() -> int:
    result = run_fixture_suite()
    print(render_markdown(result))
    if not result.all_passed:
        for failed in (item for item in result.checks if not item.passed):
            print(f"[FAIL] {failed.id}: {failed.detail}")
    return 0 if result.all_passed else 1


if __name__ == "__main__":  # pragma: no cover - 手工回归入口
    raise SystemExit(main())
