"""Download Northwind and the textbook, load MySQL and create the SELECT-only user.

Run `docker compose up -d --wait` first, then `uv run python scripts/setup_data.py`.
Pass --reset to drop the MySQL database and load it again. Views are not loaded.
"""

import argparse
import hashlib
import sqlite3
import sys
import urllib.request
from pathlib import Path

import mysql.connector

# Do not depend on the editable install's .pth file.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from querymind.config import BOOK_PATH, Settings

URL = (
    "https://raw.githubusercontent.com/jpwhite3/northwind-SQLite3/"
    "807e2172c45402a1873cfd68b51e36959470fd2e/dist/northwind.db"
)
SHA256 = "2f4f5c68dfcd33ba27373eae48c7a4869800c68095ee0f9f0da494f83382a877"
# "Database Design, 2nd Edition", Watt and Eng, CC BY 4.0, from the BC public repository.
BOOK_URL = "https://dc.arcabc.ca/_flysystem/repo-bin/2021-10/dc_51320_1.pdf"
BOOK_SHA256 = "112022e716455d9b203db1e88560572800e141f282aa2d96475bcdcaf9b76a5d"
TYPES = {
    "INTEGER": "INT",
    "NUMERIC": "DECIMAL(19,4)",
    "REAL": "DOUBLE",
    "DATE": "DATE",
    "DATETIME": "DATETIME",
    "BLOB": "MEDIUMBLOB",
}
BATCH = 5000


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(url: str, expected: str, path: Path) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        print(f"Downloading {url}")
        urllib.request.urlretrieve(url, part)
        if sha256(part) != expected:
            sys.exit(f"Downloaded file has the wrong SHA-256. Left at {part} for inspection.")
        part.replace(path)
    if sha256(path) != expected:
        sys.exit(f"{path} is not the expected file. Move it away and run this again.")


def tables(source: sqlite3.Connection) -> list[str]:
    query = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    return [name for (name,) in source.execute(query)]


def create_table_sql(source: sqlite3.Connection, table: str) -> str:
    info = source.execute(f"PRAGMA table_info({quote(table)})").fetchall()
    parts = []
    for _, column, declared, not_null, _, pk in info:
        if declared == "TEXT":
            longest = source.execute(f"SELECT MAX(LENGTH({quote(column)})) FROM {quote(table)}")
            # VARCHAR where it fits, because MySQL cannot use TEXT in a key.
            kind = "VARCHAR(255)" if (longest.fetchone()[0] or 0) <= 255 else "TEXT"
        else:
            kind = TYPES[declared]
        parts.append(f"{quote(column)} {kind}{' NOT NULL' if not_null or pk else ''}")
    keys = [quote(row[1]) for row in sorted(info, key=lambda row: row[5]) if row[5]]
    if keys:
        parts.append(f"PRIMARY KEY ({', '.join(keys)})")
    for row in source.execute(f"PRAGMA foreign_key_list({quote(table)})"):
        parent, column, parent_column = row[2], row[3], row[4]
        parts.append(
            f"FOREIGN KEY ({quote(column)}) REFERENCES {quote(parent)} ({quote(parent_column)})"
        )
    return f"CREATE TABLE {quote(table)} ({', '.join(parts)})"


def load(source: sqlite3.Connection, connection, cursor) -> None:
    cursor.execute("SET FOREIGN_KEY_CHECKS = 0")  # so tables can be created in any order
    for table in tables(source):
        cursor.execute(create_table_sql(source, table))
        rows = source.execute(f"SELECT * FROM {quote(table)}")
        columns = ", ".join(quote(column[0]) for column in rows.description)
        marks = ", ".join(["%s"] * len(rows.description))
        insert = f"INSERT INTO {quote(table)} ({columns}) VALUES ({marks})"
        while batch := rows.fetchmany(BATCH):
            cursor.executemany(insert, batch)
        connection.commit()
        print(f"Loaded {table}")
    cursor.execute("SET FOREIGN_KEY_CHECKS = 1")


def create_reader(cursor, settings: Settings) -> None:
    account = (settings.mysql_user,)
    password = (settings.mysql_user, settings.mysql_password)
    cursor.execute("CREATE USER IF NOT EXISTS %s@'%' IDENTIFIED BY %s", password)
    cursor.execute("ALTER USER %s@'%' IDENTIFIED BY %s", password)
    cursor.execute("REVOKE ALL PRIVILEGES, GRANT OPTION FROM %s@'%'", account)
    cursor.execute(f"GRANT SELECT ON {quote(settings.mysql_database)}.* TO %s@'%'", account)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="drop and reload the MySQL database")
    args = parser.parse_args()
    settings = Settings()
    if not settings.mysql_password or not settings.mysql_admin_password:
        sys.exit("Set MYSQL_PASSWORD and MYSQL_ADMIN_PASSWORD in .env (see .env.example).")
    # create_reader strips this account's privileges, so it must never be an admin.
    if settings.mysql_user in ("root", settings.mysql_admin_user):
        sys.exit("MYSQL_USER must be a separate, unprivileged account.")

    download(URL, SHA256, settings.northwind_database)
    download(BOOK_URL, BOOK_SHA256, BOOK_PATH)
    source = sqlite3.connect(f"file:{settings.northwind_database}?mode=ro", uri=True)
    connection = mysql.connector.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_admin_user,
        password=settings.mysql_admin_password,
    )
    cursor = connection.cursor()
    database = quote(settings.mysql_database)
    if args.reset:
        cursor.execute(f"DROP DATABASE IF EXISTS {database}")
    cursor.execute(f"CREATE DATABASE IF NOT EXISTS {database}")
    cursor.execute(f"USE {database}")
    cursor.execute("SHOW TABLES")
    if cursor.fetchall():
        print("Database already has tables; not reloading (use --reset).")
    else:
        load(source, connection, cursor)
    create_reader(cursor, settings)

    for table in tables(source):
        expected = source.execute(f"SELECT COUNT(*) FROM {quote(table)}").fetchone()[0]
        cursor.execute(f"SELECT COUNT(*) FROM {quote(table)}")
        found = cursor.fetchone()[0]
        if found != expected:
            sys.exit(f"{table}: {found} rows, expected {expected}. Run again with --reset.")
        print(f"  {table}: {found} rows")
    print(f"Done. {settings.mysql_user} has SELECT on {settings.mysql_database}.")


if __name__ == "__main__":
    main()
