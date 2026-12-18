"""Fire-and-forget asyncio tasks with strong references.

asyncio 事件循环只对 task 持弱引用：``asyncio.create_task()`` 的返回值若不保存，
任务可能在执行途中被垃圾回收（Python 官方文档明确提示）。
统一通过 ``spawn()`` 派发：模块级集合持有强引用，完成后自动移除并记录未捕获异常。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Coroutine, Optional, Set

logger = logging.getLogger(__name__)

_BACKGROUND_TASKS: Set[asyncio.Task] = set()


def spawn(coro: Coroutine[Any, Any, Any], *, name: Optional[str] = None) -> asyncio.Task:
    """派发一个后台任务并保留强引用，直到任务结束。"""
    task = asyncio.create_task(coro, name=name)
    _BACKGROUND_TASKS.add(task)

    def _on_done(t: asyncio.Task) -> None:
        _BACKGROUND_TASKS.discard(t)
        if t.cancelled():
            return
        try:
            exc = t.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            logger.error("后台任务异常(%s): %s", t.get_name(), exc, exc_info=exc)

    task.add_done_callback(_on_done)
    return task


def pending_count() -> int:
    """当前仍在运行的后台任务数（诊断/测试用）。"""
    return len(_BACKGROUND_TASKS)
