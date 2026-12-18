"""Chapter Review 数据传输对象"""
from domain.shared.time_utils import to_utc_iso, utcnow_naive
from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass
class ChapterReviewDTO:
    """章节审阅 DTO"""
    status: str  # "draft", "reviewed", "approved"
    memo: str
    created_at: datetime
    updated_at: datetime

    def to_dict(self) -> dict:
        """转换为字典"""
        return {
            "status": self.status,
            "memo": self.memo,
            "created_at": to_utc_iso(self.created_at),
            "updated_at": to_utc_iso(self.updated_at)
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'ChapterReviewDTO':
        """从字典创建 DTO"""
        return cls(
            status=data.get("status", "draft"),
            memo=data.get("memo", ""),
            created_at=datetime.fromisoformat(data["created_at"]) if "created_at" in data else utcnow_naive(),
            updated_at=datetime.fromisoformat(data["updated_at"]) if "updated_at" in data else utcnow_naive()
        )
