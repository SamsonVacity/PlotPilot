"""PersistenceQueue 在飞任务计数、失败留痕与 writer 标记保留。"""
import threading

import pytest

from application.engine.services.persistence_queue import PersistenceQueue


def test_wait_until_idle_waits_for_inflight_handler():
    queue = PersistenceQueue()
    channel = queue.initialize()
    entered, release = threading.Event(), threading.Event()

    def hold(_payload):
        entered.set()
        assert release.wait(5)

    queue.register_handler("hold", hold)
    queue.start_consumer()
    try:
        assert queue.push("hold", {})
        assert entered.wait(5)
        # 命令已被消费者取走（qsize 归零）但 handler 仍在执行，不能算空闲
        assert queue.wait_until_idle(timeout=0.3) is False
        release.set()
        assert queue.wait_until_idle(timeout=3.0) is True
    finally:
        release.set()
        queue.stop_consumer()
        channel.close()
        channel.join_thread()


def test_failed_command_is_recorded_for_diagnostics():
    queue = PersistenceQueue()
    channel = queue.initialize()

    def fail(_payload):
        raise ValueError("bad payload")

    queue.register_handler("fail", fail)
    queue.start_consumer()
    try:
        with pytest.raises(ValueError, match="bad payload"):
            queue.submit_and_wait("fail", {"x": 1}, timeout=3)
        assert queue._recent_failures
        last = queue._recent_failures[-1]
        assert last["command_type"] == "fail"
        assert "bad payload" in last["error"]
    finally:
        queue.stop_consumer()
        channel.close()
        channel.join_thread()


def test_stop_consumer_keeps_writer_flag_when_thread_still_alive(monkeypatch):
    queue = PersistenceQueue()

    class AliveThread:
        def join(self, timeout=None):
            return None

        def is_alive(self):
            return True

    queue._consumer_thread = AliveThread()
    cleared = []
    import infrastructure.persistence.database.write_dispatch as write_dispatch

    monkeypatch.setattr(
        write_dispatch,
        "clear_sqlite_writer_thread",
        lambda: cleared.append(True),
    )
    queue.stop_consumer()
    # 消费者线程未退出时不能清 writer 标记，否则恢复后的写会被再次入队丢写
    assert cleared == []
