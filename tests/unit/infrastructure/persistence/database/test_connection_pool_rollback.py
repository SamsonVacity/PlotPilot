"""SQLiteConnectionPool 归还连接时的未提交事务回滚与脱钩执行结果。"""
import pytest

from infrastructure.persistence.database.connection_pool import (
    PoolExecuteResult,
    SQLiteConnectionPool,
)


def _make_pool(tmp_path) -> SQLiteConnectionPool:
    pool = SQLiteConnectionPool(str(tmp_path / "pool.db"), pool_size=1)
    pool.initialize()
    with pool.get_connection() as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.commit()
    return pool


def test_uncommitted_transaction_is_rolled_back_before_reuse(tmp_path):
    pool = _make_pool(tmp_path)
    with pool.get_connection() as conn:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO items (name) VALUES ('uncommitted')")
        assert conn.in_transaction

    # 同一个连接归还后再借出：不能带着上一个借用者的半截事务
    with pool.get_connection() as conn:
        assert conn.in_transaction is False
        count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        assert count == 0
    pool.close_all()


def test_exception_leaving_connection_rolls_back(tmp_path):
    pool = _make_pool(tmp_path)
    with pytest.raises(RuntimeError, match="boom"):
        with pool.get_connection() as conn:
            conn.execute("BEGIN")
            conn.execute("INSERT INTO items (name) VALUES ('partial')")
            raise RuntimeError("boom")

    with pool.get_connection() as conn:
        assert conn.in_transaction is False
        count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        assert count == 0
    pool.close_all()


def test_execute_commits_and_returns_detached_result(tmp_path):
    pool = _make_pool(tmp_path)
    result = pool.execute("INSERT INTO items (name) VALUES (?)", ("committed",))

    assert isinstance(result, PoolExecuteResult)
    assert result.rowcount == 1
    assert isinstance(result.lastrowid, int)
    # 不再返回绑定已归还连接的裸游标
    assert not hasattr(result, "fetchone")

    with pool.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    pool.close_all()


def test_close_all_allows_reinitialize(tmp_path):
    pool = _make_pool(tmp_path)
    pool.close_all()
    assert pool._initialized is False
    pool.initialize()
    with pool.get_connection() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    pool.close_all()
