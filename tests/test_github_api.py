"""GitHub 采集层测试：全部走假 transport，不碰网络。

覆盖的是真跑时最难排查的几件事：配额耗尽、条件请求命中、分页终止条件、
issue 列表里混入 PR、时间线推断关闭 PR。
"""

import json
from datetime import datetime, timezone

import pytest

from evominer.mining.github_api import (
    GitHubClient,
    RateLimitError,
    build_issue_records,
    closing_pr_from_events,
    is_bug_issue,
)


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else []
        self.headers = headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected status {self.status_code}")


class FakeSession:
    """按 URL 前缀返回预置响应，并记录收到的请求头。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        for key, resp in self.routes.items():
            if key in url:
                return resp
        return FakeResponse(404, {"message": "Not Found"})


def _client(routes, **kw):
    kw.setdefault("token", "t" * 40)
    return GitHubClient(session=FakeSession(routes), cache_dir=kw.pop("cache_dir", "/tmp/evominer-test-cache"), **kw)


# ---------- 配额保护 ----------

def test_guard_blocks_the_next_request_once_quota_is_low():
    """配额只在收到响应后才已知，所以守卫保护的是后续请求：第一次记下 remaining=2，
    第二次必须在发出 HTTP 之前就中止。"""
    ok = FakeResponse(200, {"full_name": "pallets/flask"},
                      {"X-RateLimit-Remaining": "2", "X-RateLimit-Reset": "4102444800"})
    c = _client({"/repos/pallets/flask": ok}, min_remaining=3)
    assert c.repo_meta("pallets/flask")["full_name"] == "pallets/flask"
    assert len(c.session.calls) == 1
    with pytest.raises(RateLimitError) as exc:
        c.repo_meta("pallets/flask")
    assert "剩余配额 2" in str(exc.value)
    assert len(c.session.calls) == 1, "中止发生在发出请求之前"
    assert exc.value.reset_at is not None


def test_budget_stops_a_runaway_loop():
    routes = {"/issues": FakeResponse(200, [{"number": 1}], {"X-RateLimit-Remaining": "5000"})}
    c = _client(routes, budget=1)
    got = list(c.paginate("/repos/pallets/flask/issues"))
    assert got == [{"number": 1}]
    with pytest.raises(RateLimitError, match="请求上限 1"):
        list(c.paginate("/repos/pallets/flask/issues"))


def test_reset_time_is_exposed_for_user_hint():
    c = _client({}, min_remaining=0)
    c.rate["reset"] = 4102444800
    assert c.reset_time().year == 2100


# ---------- 条件请求与缓存 ----------

def test_second_request_sends_if_none_match_and_reports_cache_hit(tmp_path):
    body = [{"number": 7}]
    routes = {"/issues": FakeResponse(304, None, {"ETag": 'W/"abc"'})}
    c1 = _client({"/issues": FakeResponse(200, body, {"ETag": 'W/"abc"'}),
                  "X-RateLimit": {}}, cache_dir=tmp_path)
    first = c1.request("https://api.github.com/repos/pallets/flask/issues?per_page=100")
    assert first.status == 200 and first.from_cache is False

    c2 = _client(routes, cache_dir=tmp_path)
    second = c2.request("https://api.github.com/repos/pallets/flask/issues?per_page=100")
    assert second.status == 304
    assert second.from_cache is True
    assert second.items == body
    assert c2.session.calls[0]["headers"]["If-None-Match"] == 'W/"abc"'


def test_corrupt_cache_falls_back_to_a_real_request(tmp_path):
    f = tmp_path / "does-not-matter.json"
    f.write_text("{ not json", encoding="utf-8")
    c = _client({"/x": FakeResponse(200, [1], {"X-RateLimit-Remaining": "100"})})
    assert c.request("https://api.github.com/x").items == [1]


# ---------- 分页 ----------

def test_pagination_follows_link_header_not_page_length():
    """中间页可能因过滤而短于 per_page，用"长度不足即终止"会静默漏数据。"""
    p1 = FakeResponse(200, [{"number": 1}, {"number": 2}],
                      {"Link": '<https://api.github.com/x?after=2>; rel="next"',
                       "X-RateLimit-Remaining": "100"})
    p2 = FakeResponse(200, [{"number": 3}], {"X-RateLimit-Remaining": "99"})
    c = _client({"after=2": p2, "/x?": p1})
    assert [i["number"] for i in c.paginate("/x", max_items=None)] == [1, 2, 3]


def test_max_items_stops_mid_page():
    p1 = FakeResponse(200, [{"number": n} for n in range(1, 101)],
                      {"Link": '<https://api.github.com/x?after=100>; rel="next"',
                       "X-RateLimit-Remaining": "100"})
    c = _client({"/x": p1})
    assert len(list(c.paginate("/x", max_items=30))) == 30


def test_missing_path_raises_lookup_error():
    c = _client({})
    with pytest.raises(LookupError):
        c.request("https://api.github.com/repos/nope/nope")


# ---------- 业务映射 ----------

def test_issue_labels_beat_title_keywords():
    assert is_bug_issue(("bug",), "Improve performance") is True
    assert is_bug_issue(("kind: bug", "help wanted"), "Something odd") is True
    assert is_bug_issue(("enhancement",), "Add support for HTTP/2") is False
    assert is_bug_issue((), "Crash when body is None") is True


def test_pull_requests_are_filtered_out_of_issue_records():
    """/issues 接口把 PR 一起返回，不滤掉会让 issue 总数虚高数倍。"""
    raws = [
        {"number": 1, "title": "ConnectionError on proxy", "state": "closed", "labels": [{"name": "bug"}],
         "created_at": "2024-01-02T03:04:05Z", "closed_at": "2024-01-05T00:00:00Z", "body": "traceback here",
         "pull_request": {"url": "https://x"}},
        {"number": 2, "title": "Crash on empty header", "state": "open", "labels": [],
         "created_at": "2024-02-02T03:04:05Z", "closed_at": None, "body": ""},
    ]
    recs = build_issue_records("psf/requests", raws)
    assert [r.issue_no for r in recs] == [2]
    assert recs[0].is_bug is True
    assert recs[0].opened_at.tzinfo is not None
    assert recs[0].closed_at is None


def test_labels_are_serialised_as_plain_names():
    recs = build_issue_records("p", [{"number": 1, "title": "x", "labels": [{"name": "needs triage"}, "bug"],
                                      "created_at": "2024-01-01T00:00:00Z", "state": "open", "body": ""}])
    assert recs[0].labels == ("needs triage", "bug")


def test_closing_pr_comes_from_merged_cross_reference():
    events = [
        {"event": "labeled", "label": {"name": "bug"}},
        {"event": "cross-referenced", "source": {"issue": {
            "number": 4421, "state": "closed", "pull_request": {"merged_at": "2024-03-01T00:00:00Z"}}}},
        {"event": "closed"},
    ]
    assert closing_pr_from_events(events) == 4421


def test_commit_closed_issue_has_no_pr():
    events = [{"event": "cross-referenced", "source": {"issue": {"number": 9, "state": "open"}}},
              {"event": "closed", "commit_id": "deadbeef"}]
    assert closing_pr_from_events(events) is None


def test_open_pr_reference_is_not_treated_as_closing():
    events = [{"event": "cross-referenced", "source": {"issue": {
        "number": 100, "state": "open", "pull_request": {}}}}]
    assert closing_pr_from_events(events) is None


def test_authored_datetime_parsing_tolerates_bad_input():
    from evominer.mining.github_api import _parse_dt
    assert _parse_dt(None) is None
    assert _parse_dt("not a date") is None
    parsed = _parse_dt("2024-01-02T03:04:05Z")
    assert isinstance(parsed, datetime) and parsed.tzinfo == timezone.utc
