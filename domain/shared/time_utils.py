"""时间工具 — 统一时区感知的 UTC 时间戳。

约定（P2 时区统一）：
- 存储层：一律 UTC naive 字符串（`utcnow_iso()`，与 SQLite `CURRENT_TIMESTAMP` 兼容）；
  需要 datetime 对象写入实体时用 `utcnow_naive()`。
- API 输出：一律带时区的 UTC ISO 8601（`to_utc_iso()`，`+00:00` 后缀）。
- 前端展示：按浏览器本地时区转换（`parseServerDate()`，无时区字符串按 UTC 解释）。

所有模块使用 `utcnow_iso()` / `utcnow_naive()` / `utcnow()` 代替已弃用的
`datetime.utcnow()` 与本地时间 `datetime.now()`，避免 naive 本地时间混入存储。
"""
from datetime import datetime, timezone
from typing import Any


def utcnow_iso() -> str:
    """返回当前 UTC 时间的 ISO 8601 字符串（无时区后缀，与历史存储格式兼容）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def utcnow_naive() -> datetime:
    """返回当前 UTC 时间的 naive datetime（用于写入实体 / 存储层字段）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utcnow() -> datetime:
    """返回当前 UTC 时区感知 datetime 对象。"""
    return datetime.now(timezone.utc)


def to_utc_iso(value: Any) -> str:
    """把 datetime / ISO 字符串规范化为带时区的 UTC ISO 8601 字符串。

    - None / 空字符串 → ""
    - naive datetime 或 naive ISO 字符串按 UTC 解释（兼容历史 UTC naive 存储）
    - 带时区的 datetime / 字符串转换为 UTC
    - 无法解析的字符串原样返回；其他类型转 str
    """
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                value = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return text
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.isoformat()
    return str(value)
