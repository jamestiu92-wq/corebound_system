"""
COREBOUND one-time SQLite -> Supabase PostgreSQL data migration.

The PostgreSQL schema must already exist in Supabase and its destination
tables must be EMPTY. This script never deletes or overwrites destination rows.

PowerShell:
  py -m pip install "psycopg[binary]"
  $env:DATABASE_URL = "postgresql://postgres.vrjbhohjycnsobdenqzx:[YOUR-DATABASE-PASSWORD]@aws-1-eu-west-1.pooler.supabase.com:5432/postgres"
  py migrate_sqlite_to_postgres_fixed.py --sqlite "database(20261215-084210).db"

Do not paste your DATABASE_URL into chat or commit it to Git.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import defaultdict, deque
from pathlib import Path

import psycopg
from psycopg import sql


def quote_ident(name: str) -> sql.Identifier:
    return sql.Identifier(name)


def get_table_names(conn: sqlite3.Connection) -> list[str]:
    return [
        row[0] for row in conn.execute(
            """SELECT name FROM sqlite_master
               WHERE type='table' AND name NOT LIKE 'sqlite_%'
               ORDER BY name"""
        )
    ]


def dependency_order(src: sqlite3.Connection, tables: list[str]) -> list[str]:
    """Topologically order tables by SQLite foreign keys; ignore self references."""
    table_set = set(tables)
    parents = {t: set() for t in tables}
    children = defaultdict(set)

    for table in tables:
        for fk in src.execute(f'PRAGMA foreign_key_list("{table}")'):
            parent = fk[2]
            if parent in table_set and parent != table:
                parents[table].add(parent)
                children[parent].add(table)

    ready = deque(sorted(t for t in tables if not parents[t]))
    ordered = []
    while ready:
        table = ready.popleft()
        ordered.append(table)
        for child in sorted(children[table]):
            parents[child].discard(table)
            if not parents[child]:
                ready.append(child)

    if len(ordered) != len(tables):
        remaining = sorted(set(tables) - set(ordered))
        raise RuntimeError(
            "Could not determine a safe table import order (cyclic foreign-key "
            f"dependencies across tables): {remaining}"
        )

    # Within users, import parent accounts (leaders/admin/reporters) before
    # team members that reference their leader_id.
    if "users" in ordered:
        ordered.remove("users")
        ordered.insert(ordered.index("departments") if "departments" in ordered else 0, "users")
    return ordered


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely copy COREBOUND SQLite records into an empty Supabase PostgreSQL database."
    )
    parser.add_argument("--sqlite", required=True, help="Path to the SQLite .db file")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Check schema, counts, and destination emptiness without copying data"
    )
    args = parser.parse_args()

    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        print("ERROR: DATABASE_URL is not set.", file=sys.stderr)
        return 1
    if db_url.startswith("postgres://"):
        db_url = "postgresql://" + db_url[len("postgres://"):]

    sqlite_path = Path(args.sqlite)
    if not sqlite_path.is_file():
        print(f"ERROR: SQLite database not found: {sqlite_path}", file=sys.stderr)
        return 1

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    src.execute("PRAGMA foreign_keys = ON")

    integrity = src.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise RuntimeError(f"SQLite integrity check failed: {integrity}")

    fk_errors = src.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"SQLite has foreign-key violations: {fk_errors[:10]}")

    tables = get_table_names(src)
    ordered = dependency_order(src, tables)
    source_counts = {
        table: src.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        for table in ordered
    }

    print(f"SQLite integrity: {integrity}")
    print(f"Tables found: {len(tables)}")
    print("Source row counts:")
    for table in ordered:
        print(f"  {table}: {source_counts[table]}")

    with psycopg.connect(db_url) as dst:
        with dst.cursor() as cur:
            cur.execute("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_type = 'BASE TABLE'
            """)
            destination_tables = {row[0] for row in cur.fetchall()}

            missing = sorted(set(tables) - destination_tables)
            if missing:
                raise RuntimeError(
                    "These SQLite tables are missing in the current Supabase schema: "
                    + ", ".join(missing)
                    + ". Apply the matching schema in Supabase first."
                )

            # Validate every source column exists in the matching destination table.
            for table in tables:
                cur.execute("""
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = %s
                """, (table,))
                dest_columns = {row[0] for row in cur.fetchall()}
                source_columns = {
                    row[1] for row in src.execute(f'PRAGMA table_info("{table}")')
                }
                absent = sorted(source_columns - dest_columns)
                if absent:
                    raise RuntimeError(
                        f"Destination table {table} is missing source columns: {absent}"
                    )

            # Refuse to merge with existing data in any source table.
            nonempty = []
            for table in tables:
                cur.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {} LIMIT 1)").format(
                    quote_ident(table)
                ))
                if cur.fetchone()[0]:
                    nonempty.append(table)
            if nonempty:
                raise RuntimeError(
                    "STOPPED: Supabase already contains rows in: "
                    + ", ".join(nonempty)
                    + ". No data was copied. Do not clear tables blindly; verify "
                      "whether these are test records or production data first."
                )

            if args.dry_run:
                print("\nDRY RUN PASSED. Supabase tables exist, columns match, "
                      "and destination tables are empty. No rows were copied.")
                return 0

            # Disable only user-defined triggers for the import transaction.
            # This prevents report-history and warning-count triggers from
            # creating duplicate/extra effects while preserving FK constraints.
            for table in ordered:
                cur.execute(
                    sql.SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(
                        quote_ident(table)
                    )
                )

            copied = {}
            for table in ordered:
                columns = [
                    row[1] for row in src.execute(f'PRAGMA table_info("{table}")')
                ]
                rows = src.execute(f'SELECT * FROM "{table}"').fetchall()

                if table == "users" and rows:
                    # The source database has self-referencing leader_id values.
                    # Put rows without leader_id first, then dependent members.
                    rows = sorted(rows, key=lambda row: (
                        row["leader_id"] is not None, row["id"]
                    ))

                if rows:
                    insert_stmt = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                        quote_ident(table),
                        sql.SQL(", ").join(map(quote_ident, columns)),
                        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                    )
                    cur.executemany(
                        insert_stmt,
                        [tuple(row[col] for col in columns) for row in rows],
                    )
                copied[table] = len(rows)

            # Set identity sequences to the maximum imported id.
            for table in ordered:
                source_cols = {
                    row[1] for row in src.execute(f'PRAGMA table_info("{table}")')
                }
                if "id" not in source_cols:
                    continue
                cur.execute(
                    "SELECT pg_get_serial_sequence(%s, 'id')",
                    (f"{table}",)
                )
                sequence_name = cur.fetchone()[0]
                if sequence_name:
                    cur.execute(
                        sql.SQL("""
                            SELECT setval(%s::regclass,
                                GREATEST(COALESCE((SELECT MAX(id) FROM {}), 1), 1),
                                EXISTS (SELECT 1 FROM {}))
                        """).format(quote_ident(table), quote_ident(table)),
                        (sequence_name,)
                    )

            # Re-enable custom triggers after all historical rows have been copied.
            for table in ordered:
                cur.execute(
                    sql.SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(
                        quote_ident(table)
                    )
                )

        # psycopg commits the complete import transaction on successful exit.
    src.close()

    print("\nMIGRATION COMPLETED. Rows copied:")
    for table in ordered:
        print(f"  {table}: {copied[table]}")
    print("\nThe SQLite source database was not modified.")
    print("Next: compare these counts with SELECT COUNT(*) in Supabase.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"\nMIGRATION FAILED: {exc}", file=sys.stderr)
        print("The PostgreSQL transaction was rolled back; the SQLite file is unchanged.",
              file=sys.stderr)
        raise SystemExit(1)
