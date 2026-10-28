"""Small shared SQL helpers used by both profiler.py and rules/engine.py.

Extracted here rather than duplicated in each module, since both ended up
needing the same identifier-quoting and single-row-query-result-mapping
logic — the same kind of cross-module duplication the Day 5 review caught
within profiler.py itself, just one level up.
"""

from __future__ import annotations

import duckdb


def quote_ident(name: str) -> str:
    """Quote a SQL identifier, escaping any embedded double quotes."""
    return '"' + str(name).replace('"', '""') + '"'


def execute_and_map(con: duckdb.DuckDBPyConnection, sql: str) -> dict[str, object]:
    """Run a single-row query and return {column_alias: value}."""
    cursor = con.execute(sql)
    row = cursor.fetchall()[0]  # drain fully so the connection can be reused
    return dict(zip((d[0] for d in cursor.description), row, strict=True))
