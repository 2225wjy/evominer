"""git 历史扫描测试。

用合成仓库精确控制"合并提交 / 重命名 / 二进制文件 / 非 ASCII 路径 / 正文含伪 numstat 行"
这几类解析陷阱，断言的是具体数值而不是"不报错"。
"""

import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from qwerty.mining.gitlog import (
    GitError,
    _parse_iso,
    count_commits,
    head_sha,
    repo_is_valid,
    scan_history,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo)] + list(args),
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture()
def synthetic(tmp_path: Path) -> Path:
    repo = tmp_path / "synth"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "测试作者")
    _git(repo, "config", "user.email", "tester@example.com")

    (repo / "a.txt").write_text("l1\nl2\nl3\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "Add initial parser module")

    (repo / "a.txt").write_text("l1\nl2-fixed\nl3\nl4\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "Fix crash in parser\n\n"
           "body with a fake numstat-looking line:\n1\t2\ta.txt\n")

    (repo / "blob.bin").write_bytes(bytes(range(256)) * 4)
    _git(repo, "add", "blob.bin")
    _git(repo, "commit", "-qam", "Add binary fixture data")

    (repo / "数据").mkdir()
    (repo / "数据" / "示例.txt").write_text("中文内容\n", encoding="utf-8")
    _git(repo, "add", "数据/示例.txt")
    _git(repo, "commit", "-qam", "Add unicode path handling")

    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "feat.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "feat.py")
    _git(repo, "commit", "-qm", "Add feature branch work")
    _git(repo, "checkout", "-q", "main")
    (repo / "main_only.py").write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", "main_only.py")
    _git(repo, "commit", "-qm", "Add main-only file")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'feature'", "feature")

    _git(repo, "mv", "a.txt", "b.txt")
    _git(repo, "commit", "-qm", "Rename parser module")
    return repo


def _by_subject(repo: Path, needle: str):
    for fact in scan_history(repo, "synth"):
        if needle.lower() in fact.message.lower():
            yield fact


def test_rejects_non_repository(tmp_path: Path):
    assert not repo_is_valid(tmp_path)
    with pytest.raises(GitError):
        list(scan_history(tmp_path, "nope"))


def test_every_commit_reaches_the_store(synthetic: Path):
    # 8 条：initial / fix / binary / unicode / feature / main-only / merge / rename
    facts = list(scan_history(synthetic, "synth"))
    assert len(facts) == count_commits(synthetic) == 8
    assert len({f.sha for f in facts}) == 8


def test_merge_commit_carries_no_files_but_is_flagged(synthetic: Path):
    merges = [f for f in scan_history(synthetic, "synth") if f.is_merge]
    assert len(merges) == 1
    m = merges[0]
    assert m.parent_count == 2
    assert m.files == ()
    assert (m.added, m.deleted) == (0, 0)


def test_non_merge_commits_have_at_most_one_parent(synthetic: Path):
    """根提交 parent_count 为 0，其余非合并提交为 1 —— 判 is_merge 只能看 >1。"""
    facts = list(scan_history(synthetic, "synth"))
    assert all(f.parent_count in (0, 1) for f in facts if not f.is_merge)
    roots = [f for f in facts if f.parent_count == 0]
    assert len(roots) == 1 and not roots[0].is_merge


def test_binary_file_counts_zero_not_crash(synthetic: Path):
    (fact,) = _by_subject(synthetic, "Add binary fixture data")
    paths = dict((p, (a, d)) for p, a, d in fact.files)
    assert "blob.bin" in paths
    assert paths["blob.bin"] == (0, 0)
    assert fact.added == 0 and fact.deleted == 0


def test_unicode_path_is_not_octal_quoted(synthetic: Path):
    (fact,) = _by_subject(synthetic, "Add unicode path handling")
    assert fact.files[0][0] == "数据/示例.txt"


def test_rename_expands_to_delete_plus_add(synthetic: Path):
    """--no-renames 是有意的：churn 需要看到"旧路径被删 + 新路径被加"。"""
    (fact,) = _by_subject(synthetic, "Rename parser module")
    paths = {p: (a, d) for p, a, d in fact.files}
    assert paths["a.txt"] == (0, 4)
    assert paths["b.txt"] == (4, 0)


def test_body_with_fake_numstat_line_does_not_leak_into_files(synthetic: Path):
    (fact,) = _by_subject(synthetic, "Fix crash in parser")
    assert "a.txt" in {p for p, _, _ in fact.files}
    assert all(not p.startswith("1\t") for p, _, _ in fact.files)
    # 正文必须完整保留，包括那行伪装成 numstat 的文本
    assert "1\t2\ta.txt" in fact.message


def test_bugfix_flag_is_computed_during_scan(synthetic: Path):
    verdicts = {f.message.splitlines()[0]: f.is_bugfix for f in scan_history(synthetic, "synth")}
    assert verdicts["Fix crash in parser"] is True
    assert verdicts["Add initial parser module"] is False


def test_author_keeps_email_for_disambiguation(synthetic: Path):
    (fact,) = _by_subject(synthetic, "Add initial parser")
    assert fact.author == "测试作者 <tester@example.com>"


def test_timestamps_keep_timezone_and_are_newest_first(synthetic: Path):
    facts = list(scan_history(synthetic, "synth"))
    assert all(f.ts.tzinfo is not None for f in facts)
    stamps = [f.ts for f in facts]
    assert stamps == sorted(stamps, reverse=True), "--date-order 应按新→旧产出"


def test_max_commits_bounds_the_scan(synthetic: Path):
    assert len(list(scan_history(synthetic, "synth", max_commits=3))) == 3


def test_head_sha_matches_last_commit(synthetic: Path):
    assert head_sha(synthetic) == list(scan_history(synthetic, "synth"))[0].sha


def test_churn_property_sums_both_sides(synthetic: Path):
    (fact,) = _by_subject(synthetic, "Rename parser module")
    assert fact.churn == fact.added + fact.deleted == 8


# --- 真实仓库冒烟测试：本地已克隆才跑，CI 上自动跳过 ---

_REAL = Path(__file__).resolve().parents[1] / "data" / "repos" / "jinja"
_REAL_REQUESTS = Path(__file__).resolve().parents[1] / "data" / "repos" / "requests"


@pytest.mark.skipif(not repo_is_valid(_REAL), reason="本地未克隆 jinja")
def test_real_repo_full_scan_completes_and_is_sane():
    facts = list(scan_history(_REAL, "pallets/jinja"))
    assert len(facts) > 2000
    assert sum(f.is_merge for f in facts) > 100
    assert sum(f.is_bugfix for f in facts) > 100
    assert all(len(f.sha) == 40 for f in facts)
    assert all(f.author for f in facts)


# --- 脏时间戳回归：psf/requests 真实存在作者时区 +518:00 的提交 ---

def test_valid_offset_passes_through_untouched():
    assert _parse_iso("2026-05-01T12:34:56+08:00").utcoffset() == timedelta(hours=8)


def test_invalid_three_digit_offset_degrades_and_reports_sha():
    seen: list[tuple[str, str]] = []
    sha = "5e6ecdad" + "0" * 32
    parsed = _parse_iso("2011-09-08T02:38:50+518:00",
                        on_anomaly=lambda kind, detail: seen.append((kind, detail)), sha=sha)
    assert (parsed.year, parsed.month, parsed.day, parsed.hour) == (2011, 9, 8, 2)
    assert parsed.utcoffset() == timedelta(0), "非法偏移被丢弃后按 UTC 记录"
    assert seen == [("invalid-offset", f"5e6ecdad 2011-09-08T02:38:50+518:00")]


def test_out_of_range_minutes_degrade_identically_on_every_version():
    """CI 矩阵真实翻车点：Python 3.12 把 `+05:99` 静默归一化成 `+06:39`，
    3.11 则直接抛错。同一份数据在两个版本算出不同时间，测试就会随机失败。
    因此偏移合法性由我们自己判定，两个越界分支必须给出同样的结果。"""
    seen: list[tuple[str, str]] = []
    parsed = _parse_iso("2020-01-01T00:00:00+05:99",
                        on_anomaly=lambda k, d: seen.append((k, d)))
    assert parsed.utcoffset() == timedelta(0)
    assert parsed.hour == 0, "墙上时间必须保留，不能按解释器版本偏移 6 小时"
    assert [k for k, _ in seen] == ["invalid-offset"]


def test_hopeless_value_raises_instead_of_inventing_a_date():
    with pytest.raises(ValueError, match="无法解析提交时间"):
        _parse_iso("not-a-date")


@pytest.mark.skipif(not repo_is_valid(_REAL_REQUESTS), reason="本地未克隆 requests")
def test_one_dirty_timestamp_no_longer_aborts_the_scan():
    """曾经一条 +518:00 就让 6497 条提交整批中断，这里必须全量跑完。"""
    anomalies: list[tuple[str, str]] = []
    facts = list(scan_history(_REAL_REQUESTS, "psf/requests",
                              on_anomaly=lambda k, d: anomalies.append((k, d))))
    assert len(facts) == count_commits(_REAL_REQUESTS)
    assert anomalies, "确实存在脏时间戳，说明这个回归用例仍在盯着真实数据"
    assert all(kind == "invalid-offset" for kind, _ in anomalies)
