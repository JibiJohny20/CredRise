"""SQLite storage, simulated clock, encryption at rest, audit log, notifications."""
import json, os, re, sqlite3, time, datetime as dt
from pathlib import Path
from cryptography.fernet import Fernet

DATA = Path(os.environ.get("CP_DATA", Path(__file__).resolve().parent.parent / "instance"))

SCHEMA = """
create table if not exists users(id integer primary key, name text, email text unique, phone text, pan text,
 pw text, role text default 'user', otp_email text, otp_phone text, verified int default 0,
 goal text, prefs text default '{}', profile text default '{}', claims text default '{}', created text);
create table if not exists consents(id integer primary key, uid int, purpose text, retention_days int, given_at text, withdrawn_at text);
create table if not exists snapshots(id integer primary key, uid int, as_of text, source text, data text,
 file_path text, confirmed int default 0, baseline int default 0, created text);
create table if not exists cases(id integer primary key, uid int, type text, account_id text, state text,
 close_reason text, data text, created text, updated text);
create table if not exists case_log(id integer primary key, case_id int, frm text, too text, actor text, ts text, evidence text);
create table if not exists proofs(id integer primary key, case_id int, name text, path text, ts text);
create table if not exists events(id integer primary key, uid int, case_id int, kind text, due text, payload text, done int default 0);
create table if not exists notifications(id integer primary key, uid int, channel text, msg text, ts text, read int default 0);
create table if not exists audit(id integer primary key, uid int, actor text, action text, detail text, ts text);
create table if not exists tasks(id integer primary key, uid int, kind text, detail text, status text default 'open', ts text);
create table if not exists support(id integer primary key, uid int, msg text, reply text, ts text);
create table if not exists meta(k text primary key, v text);
create table if not exists throttle(id integer primary key, k text, ts real);
create table if not exists case_outcomes(id integer primary key, uid int, case_id int, type text, features text,
 action_option int, outcome text, cycles int, ts text);
"""

DB_URL = os.environ.get("DATABASE_URL", "")
DEMO = lambda: os.environ.get("CP_DEMO", "0") == "1"

class PgConn:
    """psycopg2 wrapper exposing the sqlite-style API used in this module. Set DATABASE_URL to use it."""
    def __init__(self, raw):
        import psycopg2.extras
        self.raw, self._cur = raw, psycopg2.extras.RealDictCursor

    def execute(self, sql, args=()):
        cur = self.raw.cursor(cursor_factory=self._cur)
        cur.execute(sql.replace("?", "%s"), args)
        return cur

    def executescript(self, script):
        script = re.sub(r"integer primary key", "serial primary key", script)
        for stmt in filter(str.strip, script.split(";")):
            self.execute(stmt)

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        self.raw.rollback() if et else self.raw.commit()

    def close(self):
        self.raw.close()

def connect():
    if DB_URL:
        import psycopg2
        return PgConn(psycopg2.connect(DB_URL))
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DATA / "creditpath.db", timeout=15)
    c.row_factory = sqlite3.Row
    return c

def init():
    c = connect()
    try:
        with c:
            c.executescript(SCHEMA)
    finally:
        c.close()

def _rows(cur):
    return cur.fetchall() if getattr(cur, "description", None) else []

def q(sql, *args):
    c = connect()
    try:
        with c:
            return _rows(c.execute(sql, args))
    finally:
        c.close()

def one(sql, *args):
    r = q(sql, *args)
    return r[0] if r else None

def insert(table, **kw):
    cols = ",".join(kw)
    c = connect()
    try:
        with c:
            sql = f"insert into {table}({cols}) values({','.join('?' * len(kw))})"
            if DB_URL:
                cur = c.execute(sql + " returning id", list(kw.values()))
                return cur.fetchone()["id"]
            return c.execute(sql, list(kw.values())).lastrowid
    finally:
        c.close()

def get_meta(k, default=None):
    r = one("select v from meta where k=?", k)
    return r["v"] if r else default

def set_meta(k, v):
    q("insert into meta(k,v) values(?,?) on conflict(k) do update set v=excluded.v", k, str(v))

def today():
    """Real date. The fast-forward offset applies only when CP_DEMO=1, so a stale offset cannot leak into production."""
    offset = int(get_meta("clock_offset", 0)) if DEMO() else 0
    return dt.date.today() + dt.timedelta(days=offset)

def now():
    return f"{today().isoformat()} {dt.datetime.now():%H:%M:%S}"

def fernet():
    """Key comes from CP_DATA_KEY (secrets manager / env). The key file is a development fallback only."""
    env = os.environ.get("CP_DATA_KEY")
    if env:
        return Fernet(env.encode())
    if os.environ.get("CP_REQUIRE_ENV_KEYS") == "1":
        raise RuntimeError("CP_DATA_KEY must be set")
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "data.key"
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
    return Fernet(path.read_bytes())

def seal(obj):
    """Encrypt a JSON-serialisable object for storage (used for report snapshots)."""
    return "enc:" + fernet().encrypt(json.dumps(obj).encode()).decode()

def unseal(text):
    """Reads sealed text; legacy plain-JSON rows still load. Raises ValueError if the text is unreadable."""
    if isinstance(text, (bytes, memoryview)):
        text = bytes(text).decode("utf8", "replace")
    text = (text or "").lstrip("\ufeff").strip()
    try:
        if text.startswith("enc:"):
            return json.loads(fernet().decrypt(text[4:].encode()))
        return json.loads(text)
    except Exception as e:
        raise ValueError(f"unreadable snapshot data ({type(e).__name__})") from e

def try_unseal(text):
    """Like unseal, but returns None for unreadable rows instead of raising."""
    try:
        return unseal(text)
    except ValueError:
        return None

def repair_snapshots():
    """Unconfirm snapshots whose data cannot be read so one bad row cannot take the dashboard down. Returns their ids."""
    bad = [r["id"] for r in q("select id, data from snapshots where confirmed=1") if try_unseal(r["data"]) is None]
    for sid in bad:
        q("update snapshots set confirmed=0 where id=?", sid)
        print(f"[repair] snapshot {sid} was unreadable and has been unconfirmed")
    return bad

def encrypt(text):
    return fernet().encrypt(text.encode()).decode() if text else ""

def save_file(raw):
    """Stores uploads encrypted and returns the path."""
    folder = DATA / "files"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / os.urandom(16).hex()
    path.write_bytes(fernet().encrypt(raw))
    return str(path)

def read_file(path):
    return fernet().decrypt(Path(path).read_bytes())

def audit(uid, action, detail="", actor="user"):
    insert("audit", uid=uid, actor=actor, action=action, detail=detail, ts=now())

def notify(uid, msg, channel="in_app"):
    insert("notifications", uid=uid, channel=channel, msg=msg, ts=now())

def admin_task(uid, kind, detail):
    insert("tasks", uid=uid, kind=kind, detail=detail, ts=now())
