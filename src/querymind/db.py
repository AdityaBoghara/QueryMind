"""The only path for model-generated SQL to reach MySQL.

Guards: a SELECT-only account (scripts/setup_data.py), a read-only transaction, one
statement per call, a server-side timeout and a row cap. The account and the transaction
still block writes if the text checks below are fooled.
"""

import re
from typing import Literal

import mysql.connector
from mysql.connector.constants import ClientFlag

from querymind.config import Settings
from querymind.models import QueryResult

# Skips leading whitespace, "(" and comments, then requires SELECT or WITH. This turns away
# SHOW, SET and the like, which the account and transaction would otherwise let through.
# "--" only peeks at the next character: if that is the newline, the comment ends there.
_STARTS_WITH_SELECT = re.compile(
    r"(?:\s|\(|--(?=\s)[^\n]*\n|#[^\n]*\n|/\*[^*]*\*+(?:[^/*][^*]*\*+)*/)*(?:SELECT|WITH)\b",
    re.IGNORECASE,
)
_ER_QUERY_TIMEOUT = 3024
_CONNECTION_LOST = {2006, 2013, 2055}


class QueryError(Exception):
    """`kind` is "rejected" (never sent), "timeout", "failed" (MySQL refused the query) or
    "unavailable" (no usable connection, so changing the SQL will not help).
    """

    def __init__(self, kind: Literal["rejected", "timeout", "failed", "unavailable"], message: str):
        super().__init__(message)
        self.kind = kind


def unavailable() -> QueryError:
    # A fixed message: the driver's own names the server and the account.
    return QueryError("unavailable", "The database is unavailable.")


def execute(sql: str, *, max_rows: int, timeout_s: float) -> QueryResult:
    # MySQL reads a timeout of 0 as "no limit".
    if max_rows < 1 or timeout_s <= 0:
        raise ValueError("max_rows and timeout_s must be positive")
    if not _STARTS_WITH_SELECT.match(sql):
        raise QueryError("rejected", "Only a single SELECT statement is allowed.")
    # A /*+ */ hint can override the timeout, and MySQL runs the text inside /*! */.
    if "/*+" in sql or "/*!" in sql:
        raise QueryError("rejected", "Optimizer hints and executable comments are not allowed.")

    settings = Settings()
    try:
        connection = mysql.connector.connect(
            host=settings.mysql_host,
            port=settings.mysql_port,
            user=settings.mysql_user,
            password=settings.mysql_password,
            database=settings.mysql_database,
            client_flags=[-ClientFlag.MULTI_STATEMENTS],  # "-" turns the flag off
            connection_timeout=10,
            use_pure=True,
        )
    except mysql.connector.Error as error:
        raise unavailable() from error
    try:
        cursor = connection.cursor()
        milliseconds = max(1, int(timeout_s * 1000))
        cursor.execute(f"SET SESSION max_execution_time = {milliseconds}")
        cursor.execute("START TRANSACTION READ ONLY")
        cursor.execute(sql)
        columns = list(cursor.column_names)
        # shortcut: caps rows, not bytes (REPEAT() can build huge values); cap size too
        # before public deployment.
        rows = cursor.fetchmany(max_rows + 1)  # one extra row shows whether we cut any
    except mysql.connector.Error as error:
        if error.errno == _ER_QUERY_TIMEOUT:
            raise QueryError("timeout", f"Query ran longer than {timeout_s:g}s.") from error
        if error.errno in _CONNECTION_LOST:
            raise unavailable() from error
        raise QueryError("failed", error.msg) from error
    finally:
        connection.shutdown()  # drops the socket; close() would first read every row left

    return QueryResult(
        sql=sql,
        columns=columns,
        rows=[[_printable(value) for value in row] for row in rows[:max_rows]],
        row_count=min(len(rows), max_rows),
        truncated=len(rows) > max_rows,
    )


def _printable(value: object) -> object:
    """Replace binary values (images) with a label, so results can be sent as JSON."""
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    return value
