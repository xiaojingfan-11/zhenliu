from __future__ import annotations

import sqlite3
from pathlib import Path


def initialize_database(database_path: str | Path, schema_path: str | Path) -> None:
    target = Path(database_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    schema = Path(schema_path).read_text(encoding="utf-8")
    with sqlite3.connect(target) as connection:
        connection.executescript(schema)
        connection.execute(
            "INSERT OR IGNORE INTO schema_meta(version, applied_at) "
            "VALUES ('0.1.0', CURRENT_TIMESTAMP)"
        )
        connection.commit()


def list_tables(database_path: str | Path) -> set[str]:
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    return {row[0] for row in rows}
