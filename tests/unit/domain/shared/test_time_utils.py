"""时区统一（P2）回归测试：存储 naive UTC、API 输出带时区 UTC、解析无时区字符串按 UTC。"""
from datetime import datetime, timedelta, timezone

from domain.shared.time_utils import to_utc_iso, utcnow, utcnow_iso, utcnow_naive


def test_utcnow_iso_is_naive_utc_string():
    text = utcnow_iso()
    parsed = datetime.fromisoformat(text)
    assert parsed.tzinfo is None
    # 与 UTC 当前时间相差不超过 5 秒
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs((now_utc - parsed).total_seconds()) < 5


def test_utcnow_naive_is_naive_utc_datetime():
    dt = utcnow_naive()
    assert dt.tzinfo is None
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs((now_utc - dt).total_seconds()) < 5


def test_utcnow_is_aware_utc():
    dt = utcnow()
    assert dt.tzinfo is not None
    assert dt.utcoffset() == timedelta(0)


def test_to_utc_iso_treats_naive_string_as_utc():
    assert to_utc_iso("2026-12-18T01:02:03") == "2026-12-18T01:02:03+00:00"
    assert to_utc_iso("2026-12-18 01:02:03") == "2026-12-18T01:02:03+00:00"


def test_to_utc_iso_converts_offset_to_utc():
    assert to_utc_iso("2026-12-18T09:02:03+08:00") == "2026-12-18T01:02:03+00:00"
    assert to_utc_iso("2026-12-18T01:02:03Z") == "2026-12-18T01:02:03+00:00"


def test_to_utc_iso_handles_datetime_and_empty():
    naive = datetime(2026, 12, 18, 1, 2, 3)
    aware = datetime(2026, 12, 18, 9, 2, 3, tzinfo=timezone(timedelta(hours=8)))
    assert to_utc_iso(naive) == "2026-12-18T01:02:03+00:00"
    assert to_utc_iso(aware) == "2026-12-18T01:02:03+00:00"
    assert to_utc_iso(None) == ""
    assert to_utc_iso("") == ""
    assert to_utc_iso("not-a-date") == "not-a-date"


def test_chapter_review_dto_outputs_timezone_aware_utc():
    from application.audit.dtos.chapter_review_dto import ChapterReviewDTO

    dto = ChapterReviewDTO(
        status="draft",
        memo="",
        created_at=datetime(2026, 12, 18, 1, 2, 3),
        updated_at=datetime(2026, 12, 18, 1, 2, 3),
    )
    data = dto.to_dict()
    assert data["created_at"] == "2026-12-18T01:02:03+00:00"
    assert data["updated_at"] == "2026-12-18T01:02:03+00:00"
