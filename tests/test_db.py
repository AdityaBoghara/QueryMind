"""Guarded executor tests. They need the local MySQL loaded by scripts/setup_data.py."""

import threading
import time

import mysql.connector
import pytest

from querymind.config import Settings
from querymind.db import QueryError, execute

COUNT = "SELECT COUNT(*) FROM `Order Details`"


def run(sql: str, *, max_rows: int = 10, timeout_s: float = 10):
    return execute(sql, max_rows=max_rows, timeout_s=timeout_s)


def connect_as_reader():
    settings = Settings()
    return mysql.connector.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        database=settings.mysql_database,
        connection_timeout=5,
    )


@pytest.fixture(scope="module", autouse=True)
def mysql_available():
    try:
        connect_as_reader().close()
    except mysql.connector.Error as error:
        pytest.skip(f"MySQL not ready: {error.msg}")


def test_delete_is_rejected_and_nothing_changes():
    before = run(COUNT).rows
    with pytest.raises(QueryError) as error:
        run("DELETE FROM `Order Details`")
    assert error.value.kind == "rejected"
    # Starts with WITH, so it passes the text check and the server has to refuse it.
    with pytest.raises(QueryError) as error:
        run("WITH x AS (SELECT 1) DELETE FROM `Order Details`")
    assert error.value.kind == "failed"
    assert run(COUNT).rows == before


def test_reader_account_cannot_write_without_execute():
    connection = connect_as_reader()
    try:
        with pytest.raises(mysql.connector.Error, match="command denied"):
            connection.cursor().execute("DELETE FROM `Order Details` WHERE 1 = 0")
    finally:
        connection.close()


def test_rows_are_capped():
    result = run("SELECT * FROM `Order Details`", max_rows=10)
    assert (len(result.rows), result.row_count, result.truncated) == (10, 10, True)
    result = run("SELECT * FROM Shippers", max_rows=3)  # exactly at the cap
    assert (result.row_count, result.truncated) == (3, False)


@pytest.mark.parametrize("sql", ["SELECT 1; SELECT 2", "SELECT 1; DELETE FROM `Order Details`"])
def test_multiple_statements_are_rejected(sql):
    with pytest.raises(QueryError):
        run(sql)


def test_runaway_join_times_out():
    start = time.monotonic()
    with pytest.raises(QueryError) as error:
        run(
            "SELECT COUNT(*) FROM `Order Details` a, `Order Details` b "
            "WHERE a.Quantity + b.Quantity < 0",
            timeout_s=1,
        )
    assert error.value.kind == "timeout"
    assert time.monotonic() - start < 5


def test_hint_cannot_lift_the_timeout():
    with pytest.raises(QueryError) as error:
        run("SELECT /*+ MAX_EXECUTION_TIME(0) */ 1")
    assert error.value.kind == "rejected"


# A bare "--" line once hid the SELECT in a comment, so DO and SHOW reached MySQL.
@pytest.mark.parametrize("statement", ["DO SLEEP(3)", "SHOW GRANTS"])
def test_comment_cannot_hide_another_statement(statement):
    with pytest.raises(QueryError) as error:
        run(f"--\n{statement} /*\nSELECT */")
    assert error.value.kind == "rejected"


def test_bare_comment_line_is_allowed():
    assert run("--\nSELECT 1").rows == [[1]]


def test_unreachable_database_is_unavailable(monkeypatch):
    monkeypatch.setenv("MYSQL_PORT", "1")
    with pytest.raises(QueryError) as error:
        run("SELECT 1")
    assert error.value.kind == "unavailable"
    assert "127.0.0.1" not in str(error.value)


def test_connection_lost_mid_query_is_unavailable():
    def kill_the_query():
        connection = connect_as_reader()  # an account may kill its own connections
        cursor = connection.cursor()
        cursor.execute(
            "SELECT ID FROM information_schema.PROCESSLIST WHERE INFO = 'SELECT SLEEP(5)'"
        )
        for (thread,) in cursor.fetchall():
            cursor.execute(f"KILL {thread}")
        connection.close()

    killer = threading.Timer(0.5, kill_the_query)
    killer.start()
    with pytest.raises(QueryError) as error:
        run("SELECT SLEEP(5)")
    killer.join()
    assert error.value.kind == "unavailable"
