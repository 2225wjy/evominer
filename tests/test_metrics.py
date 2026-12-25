"""演化指标 SQL 测试。

用一个手工构造的小数据集验证每个指标的数值，而不是只验证"能跑不报错"——
第 6 章表格里的每个百分比都来自这些函数，口径错了整章就废了。
"""

from datetime import datetime, timedelta, timezone

import pytest

from evominer.mining import metrics
from evominer.store import EvidenceStore
from evominer.types import CommitFact, IssueRecord

T0 = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)


def _c(sha, *, author, paths, bugfix=False, strong=None, days=0, merge=False):
    added = sum(a for _, a, _ in paths)
    deleted = sum(d for _, _, d in paths)
    return CommitFact(
        sha=sha.ljust(40, "0"), project="p/x", author=author, ts=T0 + timedelta(days=days),
        message="Fix crash" if bugfix else "Add feature", is_bugfix=bugfix,
        added=added, deleted=deleted, files=tuple(paths), is_merge=merge,
        parent_count=2 if merge else 1,
        bugfix_strong=bugfix if strong is None else strong,
        bugfix_rules=("verb-defect",) if bugfix else (),
    )


@pytest.fixture
def seeded(tmp_path):
    """两条路径：hot.py 高 churn 且反复出缺陷，cold.py 稳定。"""
    store = EvidenceStore(tmp_path / "evidence.db")
    rows = [
        _c("1", author="alice <a@x>", paths=[("pkg/hot.py", 100, 20)], bugfix=True, days=0),
        _c("2", author="alice <a@x>", paths=[("pkg/hot.py", 60, 10)], bugfix=True, days=40),
        _c("3", author="bob <b@x>", paths=[("pkg/hot.py", 40, 5), ("pkg/cold.py", 5, 0)],
           bugfix=True, strong=False, days=100),
        _c("4", author="bob <b@x>", paths=[("pkg/cold.py", 10, 2)], days=110),
        _c("5", author="carol <c@x>", paths=[("docs/readme.md", 3, 1)], days=120),
        _c("6", author="alice <a@x>", paths=[], bugfix=False, merge=True, days=121),
        _c("7", author="alice <a@x>", paths=[("pkg/hot.py", 200, 50)], bugfix=True, days=130),
    ]
    store.commit_facts(rows)
    store.issue_records([
        IssueRecord(project="p/x", issue_no=10, title="Crash on empty", state="closed", is_bug=True,
                    opened_at=T0, body="x", closed_at=T0 + timedelta(days=3)),
        IssueRecord(project="p/x", issue_no=11, title="Slow", state="closed", is_bug=False,
                    opened_at=T0 + timedelta(days=10), body="x",
                    closed_at=T0 + timedelta(days=60)),
        IssueRecord(project="p/x", issue_no=12, title="TypeError deep in stack", state="open",
                    is_bug=True, opened_at=T0 + timedelta(days=20), body="x"),
    ])
    yield store
    store.close()


def test_bugfix_stats_excludes_merges_and_separates_two_calibers(seeded):
    s = metrics.bugfix_stats(seeded, "p/x")
    assert s.total == 7
    assert s.merges == 1
    assert s.non_merge == 6
    assert s.bugfix == 4, "合并提交本身不带缺陷语义，不计入"
    assert s.strict == 3, "sha=3 只有裸 fix 弱规则命中"
    assert s.weak_only == 1
    assert abs(s.ratio - 4 / 6) < 1e-9
    assert abs(s.strict_ratio - 3 / 6) < 1e-9


def test_hotspots_order_by_churn_and_report_bugfix_share(seeded):
    rows = metrics.hotspot_table(seeded, "p/x", top_n=10)
    assert rows[0]["path"] == "pkg/hot.py"
    assert rows[0]["churn"] == 100 + 20 + 60 + 10 + 40 + 5 + 200 + 50
    assert rows[0]["commits"] == 4
    assert rows[0]["bugfix_commits"] == 4
    assert rows[0]["authors"] == 2

    cold = next(r for r in rows if r["path"] == "pkg/cold.py")
    assert cold["commits"] == 2 and cold["bugfix_commits"] == 1
    assert abs(cold["bugfix_share"] - 0.5) < 1e-9


def test_merge_commit_files_are_excluded_from_hotspots(tmp_path):
    """合并提交本身不该有 numstat，但若上游塞进了 first-parent 差分，
    一次大分支合并会把热点文件整个顶上去 —— SQL 侧必须再挡一道。"""
    with EvidenceStore(tmp_path / "m.db") as store:
        store.commit_facts([
            _c("a1", author="alice <a@x>", paths=[("pkg/x.py", 100, 100)], days=0),
            _c("a2", author="bob <b@x>", paths=[("pkg/y.py", 9000, 9000)], days=1, merge=True),
        ])
        rows = {r["path"]: r for r in metrics.hotspot_table(store, "p/x", top_n=5)}
        assert set(rows) == {"pkg/x.py"}


def test_code_only_filter_drops_changelogs_and_docs(seeded):
    """实测踩到的坑：CHANGES 里满是 "Fix bug X"，会霸占"反复出问题的文件"榜首。"""
    seeded.commit_facts([
        _c("ch1", author="alice <a@x>", bugfix=True, days=0, paths=[("CHANGES", 20, 1)]),
        _c("ch2", author="bob <b@x>", bugfix=True, days=45, paths=[("CHANGES", 18, 2)]),
        _c("ch3", author="bob <b@x>", bugfix=True, days=120, paths=[("CHANGES", 22, 3)]),
    ])
    default = {r["path"] for r in metrics.hotspot_table(seeded, "p/x", top_n=10)}
    assert "docs/readme.md" not in default
    assert "pkg/hot.py" in default
    everything = {r["path"] for r in metrics.hotspot_table(seeded, "p/x", top_n=10, code_only=False)}
    assert {"docs/readme.md", "pkg/hot.py"} <= everything

    rec_default = {r["path"] for r in metrics.recurring_files(seeded, "p/x", 2, 2)}
    assert rec_default == {"pkg/hot.py"}, "变更日志不该出现在「反复出问题」清单里"
    rec_all = {r["path"] for r in metrics.recurring_files(seeded, "p/x", 2, 2, code_only=False)}
    assert "CHANGES" in rec_all


def test_root_level_test_file_is_excluded_despite_underscore(tmp_path):
    """回归测试：SQLite 的 LIKE 里 `_` 是通配符、反斜杠不是转义符，
    所以 LIKE 'test\\_%' 挡不住根目录的 test_requests.py。改用 GLOB 才正确。"""
    with EvidenceStore(tmp_path / "g.db") as store:
        for i in range(4):
            store.commit_facts([
                _c(f"t{i}", author="alice <a@x>", bugfix=True, days=i * 40,
                   paths=[("test_requests.py", 60, 10)]),
                _c(f"s{i}", author="bob <b@x>", bugfix=True, days=i * 40 + 1,
                   paths=[("requests/models.py", 60, 10)]),
                _c(f"d{i}", author="carol <c@x>", bugfix=True, days=i * 40 + 2,
                   paths=[("docs/conf.py", 60, 10)]),
            ])
        paths = {r["path"] for r in metrics.recurring_files(store, "p/x", 2, 2)}
        assert paths == {"requests/models.py"}, f"实际残留: {paths}"
        hot = {r["path"] for r in metrics.hotspot_table(store, "p/x", top_n=10)}
        assert hot == {"requests/models.py"}


def test_recurring_files_need_bugs_spread_across_months(seeded):
    rows = metrics.recurring_files(seeded, "p/x", min_months=2, min_bugs=2)
    assert [r["path"] for r in rows] == ["pkg/hot.py"]
    hit = rows[0]
    assert hit["months"] == 4, "2024-01 / 02 / 04 / 05 各一次"
    assert hit["bugfix_commits"] == 4
    assert hit["fixers"] == 2


def test_recurring_threshold_actually_filters(seeded):
    assert metrics.recurring_files(seeded, "p/x", min_months=9, min_bugs=9) == []


def test_code_age_uses_first_to_last_change_span(seeded):
    rows = {r["path"]: r for r in metrics.code_age(seeded, "p/x", top_n=10)}
    hot = rows["pkg/hot.py"]
    assert hot["commits"] == 4
    assert hot["age_days"] == 130.0


def test_author_module_coupling_reports_bus_factor(seeded):
    rows = metrics.author_module_coupling(seeded, "p/x")
    pkg = next(r for r in rows if r["module"] == "pkg")
    assert pkg["authors"] == 2
    # 触及 pkg 的是 sha 1,2,3,4,7 共 5 条；sha5 在 docs，sha6 是合并无文件
    assert pkg["commits"] == 5
    assert pkg["top_author"].startswith("alice")
    assert pkg["top_author_share"] == pytest.approx(3 / 5)


def test_monthly_series_buckets_by_utc_month(seeded):
    series = metrics.monthly_series(seeded, "p/x")
    months = {r["month"]: r for r in series}
    assert months["2024-01"]["commits"] == 1
    assert months["2024-01"]["bugfix_commits"] == 1
    assert months["2024-01"]["issues_opened"] == 2, "#10(1/15) 与 #11(1/25) 都在 1 月开"
    assert months["2024-01"]["bug_issues_opened"] == 1
    assert months["2024-01"]["issues_closed"] == 1, "#10 在 1 月关闭，不该被 3 月那行覆盖掉"
    assert months["2024-03"]["issues_closed"] == 1
    assert months["2024-03"]["issues_opened"] == 0
    assert months["2024-04"]["commits"] == 1
    assert months["2024-05"]["commits"] == 3, "day110/120/130 三条；day121 是合并提交被排除"
    assert months["2024-05"]["bugfix_commits"] == 1


def test_issue_stats_lifetimes_and_bug_share(seeded):
    st = metrics.issue_stats(seeded, "p/x")
    assert st["total"] == 3
    assert st["bug_reports"] == 2
    assert abs(st["bug_share"] - 2 / 3) < 1e-9
    assert st["never_closed"] == 1
    assert st["lifetime_p50"] == pytest.approx(3.0), "两个已关闭样本的中位数取低秩"
    assert st["bug_lifetime_p50"] == pytest.approx(3.0), "只算缺陷报告的存活时长"


def test_correlation_splits_files_into_high_and_low_churn(tmp_path):
    """需要至少 4 个"提交数 >= 3"的文件才能对半切，因此单独造一份稍大的数据。"""
    with EvidenceStore(tmp_path / "corr.db") as store:
        rows = []
        # 前 4 个文件：高 churn 且每次都带缺陷修复
        for i in range(4):
            for k in range(3):
                rows.append(_c(f"h{i}{k}", author="alice <a@x>", bugfix=True, days=i * 5 + k,
                               paths=[(f"pkg/high{i}.py", 80, 20)]))
        # 后 4 个文件：低 churn 且无缺陷修复
        for i in range(4):
            for k in range(3):
                rows.append(_c(f"l{i}{k}", author="bob <b@x>", days=30 + i * 3 + k,
                               paths=[(f"pkg/low{i}.py", 4, 1)]))
        store.commit_facts(rows)
        corr = metrics.hotspot_vs_bugfix_correlation(store, "p/x", top_n=4)
    assert corr["available"] is True
    assert corr["high_churn_files"] == corr["low_churn_files"] == 4
    assert corr["high_bugfix_share"] == pytest.approx(1.0)
    assert corr["low_bugfix_share"] == pytest.approx(0.0)
    assert corr["ratio"] is None, "低组占比为 0，倍数无定义而不是无穷大"


def test_correlation_reports_unavailable_on_thin_data(seeded):
    """"数据不够"要显式说明，不能返回一堆 0 让报告误读成"没有相关性"。"""
    thin = metrics.hotspot_vs_bugfix_correlation(seeded, "no/such-project")
    assert thin["available"] is False and "reason" in thin


def test_collect_returns_every_section(seeded):
    data = metrics.collect(seeded, "p/x")
    assert set(data) == {"project", "bugfix", "issues", "hotspots", "recurring",
                         "ages", "coupling", "monthly", "churn_vs_bugfix"}
    md = metrics  # 触发模块导入检查
    assert md is not None


def test_empty_percentiles_are_none_not_zero(tmp_path):
    with EvidenceStore(tmp_path / "e.db") as store:
        st = metrics.issue_stats(store, "nothing/here")
        assert st["total"] == 0
        assert st["bug_share"] == 0.0
        assert st["lifetime_p50"] is None
        assert st["bug_lifetime_p50"] is None
