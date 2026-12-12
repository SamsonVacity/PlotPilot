"""日志时间戳必须带时区偏移。

2026-12-12 用户报「监控 · DAG 的实时日志时间显示不对」：容器跑在 UTC，
日志行前缀和手表差 8 小时；而 SSE 里的 timestamp 原来是无偏移的 naive ISO，
前端 `new Date()` 会当成本地时间解析，于是整列时间都差一个时区。
"""
from datetime import datetime

from application.engine.services.autopilot_log_ring import (
    log_line_timestamp_iso,
    read_incremental_log_file_lines,
)


def test_log_line_timestamp_is_timezone_aware_and_keeps_wall_clock():
    line = "2026-12-12 13:33:29.166 INFO  pid=1      access    httptools_impl.py:487    127.0.0.1 - \"GET /docs\" 200"

    iso = log_line_timestamp_iso(line)

    assert iso is not None
    parsed = datetime.fromisoformat(iso)
    assert parsed.tzinfo is not None, "必须带时区偏移，否则前端会当本地时间解析"
    # 墙钟保持不变，只是补上了偏移量
    assert (parsed.year, parsed.month, parsed.day) == (2026, 12, 12)
    assert (parsed.hour, parsed.minute, parsed.second) == (13, 33, 29)


def test_log_line_timestamp_handles_comma_and_short_fraction():
    assert log_line_timestamp_iso("2026-12-12 08:00:01,5 WARN  x") is not None
    assert log_line_timestamp_iso("2026-12-12T08:00:01 INFO  x") is not None


def test_log_line_timestamp_returns_none_without_prefix():
    assert log_line_timestamp_iso("没有任何时间前缀的日志行") is None
    assert log_line_timestamp_iso("2026-13-45 99:99:99 INFO 坏时间") is None
    assert log_line_timestamp_iso("") is None


def test_incremental_file_lines_use_own_timestamp_not_read_time(tmp_path):
    """重放历史日志时不能把「读取时刻」当事件时间，否则整屏都是当前时间。"""
    log = tmp_path / "plotpilot.log"
    log.write_text(
        '2026-12-12 03:23:52.001 ERROR pid=17  engine  [novel-abc123] 审校失败\n',
        encoding="utf-8",
    )

    lines, cursor = read_incremental_log_file_lines(str(log), "novel-abc123", 0)

    assert cursor > 0
    assert len(lines) == 1
    parsed = datetime.fromisoformat(lines[0]["timestamp"])
    assert parsed.tzinfo is not None
    assert (parsed.year, parsed.month, parsed.day) == (2026, 12, 12)
    assert (parsed.hour, parsed.minute, parsed.second) == (3, 23, 52)


def test_incremental_file_lines_falls_back_to_now_when_prefix_missing(tmp_path):
    log = tmp_path / "plotpilot.log"
    log.write_text("[novel-abc123] 没有时间前缀的一行\n", encoding="utf-8")

    lines, _ = read_incremental_log_file_lines(str(log), "novel-abc123", 0)

    assert len(lines) == 1
    assert datetime.fromisoformat(lines[0]["timestamp"]).tzinfo is not None
