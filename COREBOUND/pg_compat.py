"""Small SQLite-style DB-API compatibility layer backed by Supabase PostgreSQL.
The COREBOUND app uses parameterized SQLite-style '?' placeholders and row indexing.
"""
import os, re
import psycopg2
from psycopg2.extras import RealDictCursor

class HybridRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

class Cursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount
    def fetchone(self):
        row = self._cur.fetchone()
        return HybridRow(row) if row is not None else None
    def fetchall(self):
        return [HybridRow(r) for r in self._cur.fetchall()]
    def __iter__(self):
        for row in self._cur:
            yield HybridRow(row)

class Connection:
    def __init__(self, dsn):
        if not dsn:
            raise RuntimeError("DATABASE_URL is missing. Add your Supabase PostgreSQL connection string.")
        self._conn = psycopg2.connect(dsn, sslmode="require", connect_timeout=10)
        self._conn.autocommit = False
        self.row_factory = None
    def _translate(self, sql):
        q = sql.strip()
        if q.upper().startswith("PRAGMA "):
            return None
        q = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", q, flags=re.I)
        ignore = bool(re.search(r"\bINSERT\s+OR\s+IGNORE\b", sql, re.I))
        # Preserve case-insensitive account comparisons ONLY in predicates.
        # Do not rewrite UPDATE SET assignments: PostgreSQL requires a bare
        # target column (username = %s), not LOWER(username) = LOWER(...).
        ci_cols = r"(?:username|email|original_username|original_email)"
        where_match = re.search(r"\bWHERE\b", q, flags=re.I)
        if where_match:
            head, predicate = q[:where_match.start()], q[where_match.start():]
            predicate = re.sub(
                rf"\b({ci_cols})\s*=\s*\?\s*(?:COLLATE\s+NOCASE)?",
                r"LOWER(\1)=LOWER(?)",
                predicate,
                flags=re.I,
            )
            predicate = re.sub(
                rf"\b({ci_cols})\s*<>\s*'([^']*)'\s*(?:COLLATE\s+NOCASE)?",
                r"LOWER(\1)<>LOWER('\2')",
                predicate,
                flags=re.I,
            )
            q = head + predicate
        q = re.sub(r"\bORDER\s+BY\s+([A-Za-z_][\w.]*)\s+COLLATE\s+NOCASE", r"ORDER BY LOWER(\1)", q, flags=re.I)
        q = re.sub(r"\bCOLLATE\s+NOCASE\b", "", q, flags=re.I)
        # SQLite datetime modifiers used by COREBOUND.
        def dt(m):
            modifier = m.group(1)
            if not modifier:
                return "TO_CHAR(CURRENT_TIMESTAMP AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS')"
            mm = re.fullmatch(r"([+-])(\d+)\s+(minute|minutes|hour|hours|day|days|month|months)", modifier.strip(), re.I)
            if mm:
                sign, n, unit = mm.groups()
                unit = unit.lower().rstrip('s')
                op = '+' if sign == '+' else '-'
                return f"TO_CHAR((CURRENT_TIMESTAMP AT TIME ZONE 'UTC') {op} INTERVAL '{n} {unit}','YYYY-MM-DD HH24:MI:SS')"
            return "TO_CHAR(CURRENT_TIMESTAMP AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS')"
        q = re.sub(r"datetime\('now'(?:\s*,\s*'([^']+)')?\)", dt, q, flags=re.I)
        q = re.sub(r"strftime\('%Y-%m',\s*([\w.]+)\)", r"TO_CHAR((\1)::timestamp, 'YYYY-MM')", q, flags=re.I)
        q = re.sub(r"date\(\s*([A-Za-z_][\w.]*)\s*\)", r"(\1)::date", q, flags=re.I)
        q = re.sub(r"date\(\s*\?\s*\)", r"CAST(? AS DATE)", q, flags=re.I)
        q = re.sub(r"\bLIKE\b", "ILIKE", q, flags=re.I)
        q = q.replace("?", "%s")
        if ignore:
            q = q.rstrip().rstrip(';') + " ON CONFLICT DO NOTHING"
        return q
    def execute(self, sql, params=None):
        translated = self._translate(sql)
        cur = self._conn.cursor(cursor_factory=RealDictCursor)
        if translated is None:
            return Cursor(cur)
        params = params or ()
        is_insert = bool(re.match(r"\s*INSERT\s+INTO\s+", translated, re.I))
        if is_insert and "RETURNING" not in translated.upper():
            translated = translated.rstrip().rstrip(';') + " RETURNING id"
        cur.execute(translated, params)
        last = None
        if is_insert:
            row = cur.fetchone()
            if row:
                last = row.get("id")
        return Cursor(cur, last)
    def executemany(self, sql, seq):
        translated = self._translate(sql)
        cur = self._conn.cursor()
        cur.executemany(translated, seq)
        return Cursor(cur)
    def executescript(self, script):
        # Runtime schema changes are intentionally disabled. Retained only for legacy CLI compatibility.
        raise RuntimeError("Schema DDL must be applied in the Supabase SQL Editor, not at runtime.")
    def commit(self): self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self): self._conn.close()
    def __enter__(self): return self
    def __exit__(self, typ, value, tb):
        if typ is None: self.commit()
        else: self.rollback()
        self.close()

# Match the exception names used by the original application.
Error = psycopg2.Error
IntegrityError = psycopg2.IntegrityError
OperationalError = psycopg2.OperationalError
Row = HybridRow

def connect(_path=None, **_kwargs):
    dsn = os.environ.get("DATABASE_URL") or os.environ.get("SUPABASE_DB_URL")
    return Connection(dsn)
