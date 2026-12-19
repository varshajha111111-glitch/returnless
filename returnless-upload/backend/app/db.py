import json, os, sqlite3, threading, time, uuid
PATH = os.getenv("DB_PATH", "returnless.db")
_lock = threading.Lock()
_c = sqlite3.connect(PATH, check_same_thread=False); _c.row_factory = sqlite3.Row
_c.executescript("""
create table if not exists datasets(id text primary key, name text, created real, notes text, skus text);
create table if not exists runs(id text primary key, dataset_id text, sku text, created real, status text, payload text, decision text);
create table if not exists inbox(id integer primary key autoincrement, ts real, payload text);
create table if not exists audit(id integer primary key autoincrement, ts real, actor text, event text, detail text);
""")
def uid(p): return p + "_" + uuid.uuid4().hex[:10]
def q(sql, a=()):
    with _lock: return [dict(r) for r in _c.execute(sql, a).fetchall()]
def x(sql, a=()):
    with _lock: _c.execute(sql, a); _c.commit()
def audit(actor, event, detail): x("insert into audit(ts,actor,event,detail) values(?,?,?,?)", (time.time(), actor, event, json.dumps(detail)))
