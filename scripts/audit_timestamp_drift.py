"""存量时间戳漂移巡检（只读，不修改任何数据）。

背景：P2 之前部分写入点使用 `datetime.now()`（本地时间 naive）写入 UTC 存储列。
在东八区（UTC+8）机器上，这些行会比真实 UTC 时间「快 8 小时」，在 UTC 现在之后的
时间即属于漂移行。本脚本只做统计与抽样，供决定是否执行一次性修正。

用法：
    python scripts/audit_timestamp_drift.py [--db path/to/db.sqlite]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# 受影响的表与时间列（P2 之前用 datetime.now() 写入的路径）
TARGET_COLUMNS = {
    "story_nodes": ["created_at", "updated_at"],
    "chapter_elements": ["created_at"],
    "worldbuilding": ["created_at", "updated_at"],
    "novels": ["created_at", "updated_at"],
    "chapters": ["created_at", "updated_at"],
}


def _parse_naive_utc(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def audit(db_path: Path) -> int:
    if not db_path.exists():
        print(f"数据库不存在: {db_path}")
        return 1
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    total_anomalies = 0
    for table, columns in TARGET_COLUMNS.items():
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            continue
        for column in columns:
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                continue
            rows = conn.execute(f"SELECT rowid, {column} FROM {table}").fetchall()
            future_rows = []
            for rowid, value in rows:
                dt = _parse_naive_utc(value)
                if dt is not None and dt > now_utc:
                    future_rows.append((rowid, value))
            if future_rows:
                total_anomalies += len(future_rows)
                print(
                    f"[!] {table}.{column}: {len(future_rows)}/{len(rows)} 行时间晚于当前 UTC"
                    f"（疑似本地时间写入，示例: {future_rows[:3]}）"
                )
            else:
                print(f"[ok] {table}.{column}: {len(rows)} 行，无未来时间")
    conn.close()
    print(f"\n合计疑似漂移行: {total_anomalies}")
    if total_anomalies:
        print("如需修正，请先备份数据库后按 UTC+8 偏差回拨（-8h）相关列。")
    return 0


def main() -> int:
    default_db = Path(__file__).resolve().parents[1] / "data" / "plotpilot.db"
    parser = argparse.ArgumentParser(description="存量时间戳漂移巡检（只读）")
    parser.add_argument("--db", type=Path, default=default_db, help="SQLite 数据库路径")
    args = parser.parse_args()
    return audit(args.db)


if __name__ == "__main__":
    sys.exit(main())
