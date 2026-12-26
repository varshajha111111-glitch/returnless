"""Storage. With DATABASE_URL (Postgres, e.g. a free Neon database) data is kept permanently, even when the server restarts.
Without it, a local SQLite file is used (fine on a laptop; on free hosting it is wiped at every restart)."""
import json, os, sqlite3, threading, time, uuid

URL = os.getenv("DATABASE_URL", "").strip()
PG = URL.startswith(("postgres://", "postgresql://"))
_lock = threading.Lock()

SCHEMA = """
create table if not exists datasets(id text primary key, name text, created double precision, notes text, skus text);
create table if not exists runs(id text primary key, dataset_id text, sku text, created double precision, status text, payload text, decision text);
create table if not exists audit(id {auto}, ts double precision, actor text, event text, detail text);
create table if not exists users(id text primary key, email text unique, name text, pw text, created double precision);
create table if not exists sessions(token text primary key, user_id text, created double precision, expires double precision);
create table if not exists resets(token text primary key, user_id text, expires double precision);
"""

if PG:
    import psycopg
    from psycopg.rows import dict_row
    _c = None

    def _conn():
        global _c
        if _c is None or _c.closed:
            _c = psycopg.connect(URL, autocommit=True, row_factory=dict_row, connect_timeout=15)
        return _c

    def _run(sql, a, fetch):
        global _c
        sql = sql.replace("?", "%s")
        if sql.lstrip().lower().startswith("insert or replace into datasets"):
            sql = sql.replace("insert or replace", "insert", 1) + " on conflict (id) do update set name=excluded.name, created=excluded.created, notes=excluded.notes, skus=excluded.skus"
        for attempt in (1, 2):   # free databases close idle connections; reconnect once and retry
            try:
                with _conn().cursor() as cur:
                    cur.execute(sql, a)
                    return [dict(r) for r in cur.fetchall()] if fetch else None
            except psycopg.OperationalError:
                _c = None
                if attempt == 2: raise

    with _lock:
        for stmt in SCHEMA.format(auto="bigserial primary key").split(";"):
            if stmt.strip(): _run(stmt, (), False)
else:
    _c = sqlite3.connect(os.getenv("DB_PATH", "returnless.db"), check_same_thread=False); _c.row_factory = sqlite3.Row
    _c.executescript(SCHEMA.format(auto="integer primary key autoincrement"))

    def _run(sql, a, fetch):
        cur = _c.execute(sql, a)
        if fetch: return [dict(r) for r in cur.fetchall()]
        _c.commit()

# Columns added after the first release. Each is added once; existing data is kept.
for _t, _col in (("datasets", "owner"), ("datasets", "meta"), ("runs", "owner")):
    try:
        with _lock: _run(f"alter table {_t} add column {'if not exists ' if PG else ''}{_col} text", (), False)
    except Exception: pass   # SQLite: column already there

KIND = "postgres" if PG else "sqlite"
def uid(p): return p + "_" + uuid.uuid4().hex[:10]
def q(sql, a=()):
    with _lock: return _run(sql, a, True)
def x(sql, a=()):
    with _lock: _run(sql, a, False)
def audit(actor, event, detail): x("insert into audit(ts,actor,event,detail) values(?,?,?,?)", (time.time(), actor, event, json.dumps(detail)))
