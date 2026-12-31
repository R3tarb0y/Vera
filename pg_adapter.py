"""Minimal SQLite-compatible facade over PostgreSQL (psycopg 3).

The application service layer was written against ``sqlite3`` connections:
``?`` placeholders, ``row["col"]`` / ``row[0]`` access, ``rowid`` ordering,
``INSERT OR IGNORE`` / ``INSERT OR REPLACE``, ``COLLATE NOCASE`` and a handful
of ``sqlite3.IntegrityError`` catches.

This module lets the *same* service code run on Neon Postgres in cloud mode
without forking the business logic:

* ``?`` placeholders are rewritten to psycopg ``%s`` (outside string literals).
* ``rowid`` becomes a real ``__rowid`` identity column added to every table
  by :func:`translate_schema` (SQLite tables have an implicit rowid; Postgres
  tables do not).  It is never selected by name in application code except
  through ``SELECT *``, where it is simply an extra key.
* ``COLLATE NOCASE`` comparisons become ``LOWER(x) = LOWER(?)``.
* ``INSERT OR IGNORE INTO t (...)`` becomes ``ON CONFLICT DO NOTHING`` and
  ``INSERT OR REPLACE INTO meta`` becomes an upsert on the primary key.
* ``NUMERIC`` becomes ``DOUBLE PRECISION`` so values round-trip as JSON-safe
  floats (SQLite NUMERIC affinity behaved the same way for this app).
* Booleans are adapted to ``int`` because every flag column in the schema is
  ``INTEGER`` (SQLite has no BOOLEAN type; psycopg would otherwise send a
  PostgreSQL ``boolean`` literal and Postgres would reject it).
* psycopg unique-violation / foreign-key errors are re-raised as
  ``sqlite3.IntegrityError`` and other DB errors as ``sqlite3.Error`` so the
  existing ``except sqlite3.…`` handlers keep working unchanged.

Prepared statements are disabled (``prepare_threshold=None``) because Neon
transaction-mode pooling (PgBouncer) cannot reuse named prepared statements
across transactions.

This module is only imported for cloud mode.  Local loopback mode keeps using
the real ``sqlite3`` driver.
"""

from __future__ import annotations

import re
import sqlite3

import psycopg

# Re-exported so server.py can catch the same exception types in both modes.
IntegrityError = sqlite3.IntegrityError
OperationalError = sqlite3.OperationalError


class PgRow:
    """sqlite3.Row-like read-only mapping/sequence over one result row."""

    __slots__ = ("_keys", "_values", "_index")

    def __init__(self, keys: list[str], values: tuple):
        self._keys = keys
        self._values = values
        self._index: dict[str, int] = {}
        for position, key in enumerate(keys):
            # First occurrence wins, mirroring sqlite3.Row name lookup.
            self._index.setdefault(key, position)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._values[self._index[key]]

    def __contains__(self, key) -> bool:
        return key in self._index

    def keys(self) -> list[str]:
        return list(self._keys)

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        body = ", ".join(f"{k}={v!r}" for k, v in zip(self._keys, self._values))
        return f"PgRow({body})"


# ---------------------------------------------------------------------------
# SQL translation
# ---------------------------------------------------------------------------

def _outside_literals(sql: str, transform) -> str:
    """Apply *transform* only to the parts of *sql* outside '…' literals."""
    parts = re.split(r"('(?:[^']|'')*')", sql)
    for index in range(0, len(parts), 2):
        parts[index] = transform(parts[index])
    return "".join(parts)


def _translate_chunk(chunk: str) -> str:
    # rowid -> the emulated identity column.  \b keeps identifiers that merely
    # contain "rowid" intact; ordering-only uses are fine in Postgres as long
    # as the query is not DISTINCT/GROUP BY over a projection hiding it (the
    # one GROUP BY query in the codebase does not order by rowid).
    chunk = re.sub(r"\browid\b", "__rowid", chunk, flags=re.I)
    chunk = re.sub(r"\bCOLLATE\s+NOCASE\b", "", chunk, flags=re.I)
    return chunk


def _lower_nocase(sql: str) -> str:
    pattern = re.compile(
        r"(\b\w+(?:\.\w+)?|LOWER\([^)]*\))\s*=\s*(\?|'(?:[^']|'')*')",
        re.I,
    )

    def repl(match: re.Match) -> str:
        left, right = match.group(1), match.group(2)
        return f"LOWER({left}) = LOWER({right})"

    return pattern.sub(repl, sql)


_CONFLICT_TARGETS = {
    "meta": "key",
    "master_references": "kind, code",
    "master_rules": "field",
}


def translate_sql(sql: str) -> str:
    """Translate one application SQL statement from SQLite to Postgres."""
    sql = _outside_literals(sql, _translate_chunk)
    # Case-insensitive equality that was expressed via COLLATE NOCASE removal
    # above: only rewrite the known username/code comparisons.  The patterns
    # below are applied before placeholder conversion so `?` is still `?`.
    sql = re.sub(
        r"username\s*=\s*\?",
        "LOWER(username) = LOWER(?)",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"(UNDERSTANDABLE_NO_OP)",  # placeholder never present; keeps regex simple
        r"\1",
        sql,
    )
    sql = re.sub(
        r"code\s*=\s*\?\s+COLLATE",
        "code = ? COLLATE",
        sql,
        flags=re.I,
    )
    # `code=? COLLATE NOCASE` was stripped to `code=?`; make it case-insensitive.
    sql = re.sub(
        r"\bcode\s*=\s*\?(?=\s*(?:AND|OR|WHERE|GROUP|ORDER|LIMIT|\)|,|$))",
        "LOWER(code) = LOWER(?)",
        sql,
        flags=re.I,
    )
    # ORDER BY username (was `username COLLATE NOCASE`).
    sql = re.sub(
        r"ORDER\s+BY\s+role\s*=\s*'master'\s+DESC\s*,\s*username\b",
        "ORDER BY (role = 'master') DESC, LOWER(username)",
        sql,
        flags=re.I,
    )
    sql = _convert_insert_or(sql)
    # PgCursor always binds a parameter tuple. Escape existing percent signs
    # (including LIKE patterns) before generating psycopg placeholders.
    sql = _outside_literals(sql.replace("%", "%%"), lambda c: c.replace("?", "%s"))
    return sql.strip()


def _convert_insert_or(sql: str) -> str:
    match = re.match(
        r"\s*INSERT\s+OR\s+(IGNORE|REPLACE)\s+INTO\s+(\w+)\b(.*)$",
        sql,
        flags=re.I | re.S,
    )
    if not match:
        return sql
    mode, table, rest = match.group(1).upper(), match.group(2), match.group(3)
    target = _CONFLICT_TARGETS.get(table.casefold())
    if target is None:
        raise ValueError(f"INSERT OR {mode} into {table!r} has no Postgres conflict target")
    if mode == "IGNORE":
        clause = f" ON CONFLICT ({target}) DO NOTHING"
    else:  # REPLACE == upsert overwriting every non-key column
        columns_match = re.search(r"\(([^)]*)\)\s*VALUES", rest, flags=re.I | re.S)
        columns = [c.strip() for c in columns_match.group(1).split(",")] if columns_match else []
        key_columns = {c.strip() for c in target.split(",")}
        updates = [c for c in columns if c not in key_columns]
        if not updates:
            clause = f" ON CONFLICT ({target}) DO NOTHING"
        else:
            assignments = ", ".join(f"{c} = EXCLUDED.{c}" for c in updates)
            clause = f" ON CONFLICT ({target}) DO UPDATE SET {assignments}"
    return f"INSERT INTO {table}{rest.rstrip().rstrip(';')}{clause}"


def translate_schema(schema_sql: str) -> str:
    """Translate the embedded SQLite DDL to Postgres DDL.

    * ``INTEGER PRIMARY KEY AUTOINCREMENT`` -> identity primary key
    * ``NUMERIC`` -> ``DOUBLE PRECISION`` (JSON-safe floats like SQLite)
    * ``COLLATE NOCASE`` dropped (uniqueness stays case-sensitive in
      Postgres; the service layer additionally performs case-insensitive
      lookups via ``LOWER()`` and pre-checks, matching local behaviour for
      the supported workflows)
    * every table gains ``__rowid`` identity column emulating SQLite rowid
    """
    sql = schema_sql
    sql = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
        sql,
        flags=re.I,
    )
    sql = re.sub(r"\bCOLLATE\s+NOCASE\b", "", sql, flags=re.I)
    sql = re.sub(r"\bNUMERIC\b", "DOUBLE PRECISION", sql, flags=re.I)

    def add_rowid(match: re.Match) -> str:
        return (
            match.group(0)
            + "\n    __rowid INTEGER GENERATED BY DEFAULT AS IDENTITY,"
        )

    sql = re.sub(
        r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+\w+\s*\(",
        add_rowid,
        sql,
        flags=re.I,
    )
    return sql


# ---------------------------------------------------------------------------
# Connection facade
# ---------------------------------------------------------------------------

def _adapt_params(params) -> tuple:
    if params is None:
        return ()
    adapted = []
    for value in params:
        if isinstance(value, bool):
            adapted.append(int(value))
        else:
            adapted.append(value)
    return tuple(adapted)


def _map_error(exc: Exception) -> Exception:
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate in ("23505", "23503", "23502", "23514"):
        return sqlite3.IntegrityError(str(exc))
    if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
        return sqlite3.OperationalError(str(exc))
    return sqlite3.Error(str(exc))


class PgCursor:
    def __init__(self, raw_cursor):
        self._raw = raw_cursor
        self._rows: list[PgRow] | None = None
        self._pos = 0

    def execute(self, sql: str, params=()):
        translated = translate_sql(sql)
        try:
            self._raw.execute(translated, _adapt_params(params))
        except Exception as exc:  # mapped to the sqlite3 types callers catch
            raise _map_error(exc) from exc
        self._rows = None
        self._pos = 0
        return self

    def _materialise(self) -> list[PgRow]:
        if self._rows is None:
            if self._raw.description is None:
                self._rows = []
            else:
                keys = [column.name for column in self._raw.description]
                self._rows = [PgRow(keys, tuple(row)) for row in self._raw.fetchall()]
        return self._rows

    def fetchone(self):
        rows = self._materialise()
        if self._pos >= len(rows):
            return None
        row = rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list[PgRow]:
        rows = self._materialise()
        remaining = rows[self._pos:]
        self._pos = len(rows)
        return remaining

    def __iter__(self):
        return iter(self._materialise())

    @property
    def rowcount(self) -> int:
        return self._raw.rowcount


def _split_statements(script: str) -> list[str]:
    """Split a DDL script on top-level semicolons, respecting '…' literals."""
    statements: list[str] = []
    buffer: list[str] = []
    in_literal = False
    index = 0
    while index < len(script):
        char = script[index]
        if in_literal:
            buffer.append(char)
            if char == "'":
                if index + 1 < len(script) and script[index + 1] == "'":
                    buffer.append("'")
                    index += 1
                else:
                    in_literal = False
        elif char == "'":
            in_literal = True
            buffer.append(char)
        elif char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
        else:
            buffer.append(char)
        index += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


class PgConnection:
    """One short-lived Postgres connection per service ``_connect()`` call."""

    def __init__(self, database_url: str):
        if not database_url:
            raise sqlite3.OperationalError("DATABASE_URL is not configured")
        try:
            self._raw = psycopg.connect(
                database_url,
                connect_timeout=10,
                prepare_threshold=None,  # Neon transaction pooling safety
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    def execute(self, sql: str, params=()) -> PgCursor:
        cursor = PgCursor(self._raw.cursor())
        return cursor.execute(sql, params)

    def executescript(self, script: str) -> None:
        try:
            with self._raw.cursor() as cursor:
                for statement in _split_statements(script):
                    cursor.execute(statement)
        except Exception as exc:
            raise _map_error(exc) from exc

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass

    def __enter__(self) -> "PgConnection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
        return None
