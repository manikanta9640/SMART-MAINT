"""Database layer. DATABASE_URL -> PostgreSQL; SMARTMAINT_SERVER -> SQL Server; otherwise a local SQLite file."""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
_schema_ready = set()


def load_env_files():
    """Load what `neon deploy` / `neon env pull` writes. Real environment variables win."""
    for name in (".env", ".env.local"):
        path = HERE / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env_files()


def setting(name, default=""):
    """Read from environment variables, then Streamlit secrets."""
    if os.getenv(name):
        return os.getenv(name)
    try:
        import streamlit as st
        return str(st.secrets.get(name, default))
    except Exception:
        return default


class Cursor:
    """Lets the SQL Server style queries in this project run on PostgreSQL and SQLite."""

    def __init__(self, cur, kind):
        self.cur, self.kind = cur, kind

    def _sql(self, sql):
        top = re.search(r"\bSELECT\s+TOP\s+(\d+)\b", sql, re.I)
        if top:
            sql = sql[:top.start()] + "SELECT" + sql[top.end():].rstrip(" ;\n") + f" LIMIT {top[1]}"
        return sql.replace("?", "%s") if self.kind == "postgres" else sql

    def _value(self, v):
        if hasattr(v, "item"):  # numpy scalar
            v = v.item()
        if isinstance(v, bool):
            return int(v)
        if self.kind == "sqlite" and isinstance(v, date):
            return v.isoformat()
        return v

    def execute(self, sql, params=None):
        if params:
            self.cur.execute(self._sql(sql), [self._value(v) for v in params])
        else:
            self.cur.execute(self._sql(sql))
        return self

    def executemany(self, sql, rows):
        self.cur.executemany(self._sql(sql), [[self._value(v) for v in r] for r in rows])

    def __getattr__(self, name):  # fetchone, fetchall, description, close
        return getattr(self.cur, name)


class Connection:
    def __init__(self, raw, kind):
        self.raw, self.kind = raw, kind

    def cursor(self):
        return Cursor(self.raw.cursor(), self.kind)

    def __getattr__(self, name):  # commit, rollback, close
        return getattr(self.raw, name)


def create_tables(conn):
    """Build any missing tables from main.sql, translated for PostgreSQL or SQLite."""
    cur = conn.cursor()
    if conn.kind == "postgres":
        cur.execute("CREATE SCHEMA IF NOT EXISTS dbo")
    for block in re.split(r"^GO\s*$", (HERE / "main.sql").read_text(encoding="utf-8-sig"), flags=re.M):
        start = block.find("CREATE TABLE")
        if start < 0:
            continue
        sql = block[start:].strip().rstrip(";").replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS")
        identity = "SERIAL PRIMARY KEY" if conn.kind == "postgres" else "INTEGER PRIMARY KEY AUTOINCREMENT"
        sql = sql.replace("INT IDENTITY(1,1) PRIMARY KEY", identity).replace("NVARCHAR(MAX)", "TEXT")
        sql = re.sub(r"\bDATETIME2\b", "TIMESTAMP", sql)
        sql = re.sub(r"\bBIT\b", "SMALLINT", sql)
        sql = re.sub(r"\bFLOAT\b", "DOUBLE PRECISION", sql)
        if conn.kind == "sqlite":
            sql = sql.replace("REFERENCES dbo.", "REFERENCES ")
        cur.execute(sql)
    cur.execute("""CREATE TABLE IF NOT EXISTS dbo.app_users (username VARCHAR(50) PRIMARY KEY,
        salt VARCHAR(32) NOT NULL, pwd_hash VARCHAR(128) NOT NULL, role VARCHAR(10) NOT NULL)""")
    conn.commit()


def get_connection(server=None, database=None, **_):
    url = setting("DATABASE_URL")
    server = server or setting("SMARTMAINT_SERVER")
    if server:  # SQL Server: run main.sql once in SSMS first
        import pyodbc
        driver = setting("SMARTMAINT_DRIVER", "ODBC Driver 18 for SQL Server")
        user = setting("SMARTMAINT_USER")
        auth = f"UID={user};PWD={setting('SMARTMAINT_PASSWORD')};" if user else "Trusted_Connection=yes;"
        conn = pyodbc.connect(f"DRIVER={{{driver}}};SERVER={server};"
                              f"DATABASE={database or setting('SMARTMAINT_DB', 'SmartMaint')};"
                              f"{auth}TrustServerCertificate=yes;")
        conn.cursor().execute("""IF OBJECT_ID('dbo.app_users','U') IS NULL
            CREATE TABLE dbo.app_users (username VARCHAR(50) PRIMARY KEY, salt VARCHAR(32) NOT NULL,
            pwd_hash VARCHAR(128) NOT NULL, role VARCHAR(10) NOT NULL)""")
        conn.commit()
        return conn
    if url:
        import psycopg2
        if url not in _schema_ready:  # create tables once, over the direct connection
            setup = Connection(psycopg2.connect(setting("DATABASE_URL_UNPOOLED") or url), "postgres")
            try:
                create_tables(setup)
            finally:
                setup.close()
            _schema_ready.add(url)
        return Connection(psycopg2.connect(url), "postgres")
    else:
        raw = sqlite3.connect(":memory:", timeout=30)
        raw.execute("ATTACH DATABASE ? AS dbo", (str(HERE / "smartmaint.db"),))
        conn = Connection(raw, "sqlite")
    create_tables(conn)
    return conn


def read_sql_df(query, conn, params=None):
    cursor = conn.cursor()
    try:
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
        columns = [c[0] for c in cursor.description]
        rows = [[float(v) if isinstance(v, Decimal) else v for v in r] for r in cursor.fetchall()]
    finally:
        cursor.close()
    return pd.DataFrame(rows, columns=columns)
