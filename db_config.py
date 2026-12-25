"""Microsoft SQL Server connection and DataFrame helper for SmartMaint."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import pandas as pd
import pyodbc

PREFERRED_DRIVERS = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "SQL Server",
)


def pick_sql_server_driver() -> str:
    """Select the newest available SQL Server ODBC driver installed on Windows."""
    env_driver = os.getenv("SMARTMAINT_DRIVER", "").strip()
    if env_driver:
        return env_driver
    installed = set(pyodbc.drivers())
    for drv in PREFERRED_DRIVERS:
        if drv in installed:
            return drv
    raise RuntimeError(
        "No SQL Server ODBC driver found. Install 'ODBC Driver 18 for SQL Server'."
    )


def build_connection_string(
    server: str | None = None,
    database: str | None = None,
    username: str | None = None,
    password: str | None = None,
    trusted_connection: bool | None = None,
) -> str:
    """Build a pyodbc connection string for SmartMaint on SQL Server."""
    srv = (server or os.getenv("SMARTMAINT_SERVER") or r"localhost").strip()
    db = (database or os.getenv("SMARTMAINT_DB") or "SmartMaint").strip()
    user = (username if username is not None else os.getenv("SMARTMAINT_USER", "")).strip()
    pwd = password if password is not None else os.getenv("SMARTMAINT_PASSWORD", "")

    if trusted_connection is None:
        env_trusted = os.getenv("SMARTMAINT_TRUSTED", "").strip().lower()
        use_trusted = (env_trusted in ("1", "true", "yes")) if env_trusted else (not bool(user))
    else:
        use_trusted = trusted_connection

    driver = pick_sql_server_driver()
    parts = [
        f"DRIVER={{{driver}}}",
        f"SERVER={srv}",
        f"DATABASE={db}",
    ]
    if use_trusted:
        parts.append("Trusted_Connection=yes")
    else:
        parts.append(f"UID={user}")
        parts.append(f"PWD={pwd}")

    # Driver 18 enables Encrypt=yes by default; TrustServerCertificate=yes prevents local self-signed errors.
    if "18" in driver:
        parts.append("Encrypt=Optional")
        parts.append("TrustServerCertificate=yes")

    return ";".join(parts) + ";"


def get_connection(
    server: str | None = None,
    database: str | None = None,
    username: str | None = None,
    password: str | None = None,
    trusted_connection: bool | None = None,
    autocommit: bool = False,
) -> pyodbc.Connection:
    """Open a pyodbc connection to the SmartMaint SQL Server database."""
    conn_str = build_connection_string(
        server=server,
        database=database,
        username=username,
        password=password,
        trusted_connection=trusted_connection,
    )
    return pyodbc.connect(conn_str, autocommit=autocommit)


def read_sql_df(
    query: str,
    conn: pyodbc.Connection,
    params: tuple[Any, ...] | list[Any] | None = None,
) -> pd.DataFrame:
    """Execute a SELECT query via pyodbc and normalize DECIMAL/BIT columns cleanly."""
    cursor = conn.cursor()
    try:
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
        columns = [col[0] for col in cursor.description] if cursor.description else []
        rows = cursor.fetchall()
    finally:
        cursor.close()

    if not rows:
        return pd.DataFrame(columns=columns)

    cleaned_rows = []
    for row in rows:
        cleaned_rows.append(
            [float(v) if isinstance(v, Decimal) else v for v in row]
        )
    return pd.DataFrame(cleaned_rows, columns=columns)
