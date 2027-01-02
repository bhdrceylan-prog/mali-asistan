import os
import sqlite3
from datetime import datetime, date
from werkzeug.security import generate_password_hash

DATABASE_URL = os.environ.get("DATABASE_URL", "")
_default_db = os.path.join(os.path.dirname(__file__), "mali_asistan.db")
DB_PATH = os.environ.get("DB_PATH", _default_db)

_USE_PG = False
if DATABASE_URL:
    import psycopg2
    _test = psycopg2.connect(DATABASE_URL, connect_timeout=15)
    _test.close()
    _USE_PG = True
    print("[DB] PostgreSQL baglantisi basarili", flush=True)


class PgRowWrapper:
    def __init__(self, cursor):
        self.cols = [d[0] for d in cursor.description] if cursor.description else []

    def __call__(self, cursor, row):
        return dict(zip(self.cols, row))


def get_db():
    if _USE_PG:
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = False
        conn.cursor_factory = psycopg2.extras.RealDictCursor
        return PgConnection(conn)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class PgConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        sql = sql.replace("?", "%s")
        is_insert = sql.strip().upper().startswith("INSERT")
        if is_insert and "RETURNING" not in sql.upper():
            sql = sql.rstrip().rstrip(";") + " RETURNING id"
        cur = self._conn.cursor()
        cur.execute(sql, params or ())
        return PgCursor(cur, is_insert)

    def executescript(self, sql):
        cur = self._conn.cursor()
        cur.execute(sql)
        self._conn.commit()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


class PgCursor:
    def __init__(self, cur, is_insert=False):
        self._cur = cur
        self._lastrowid = None
        if is_insert:
            try:
                row = cur.fetchone()
                if row and "id" in row:
                    self._lastrowid = row["id"]
            except Exception:
                pass

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        if isinstance(row, dict):
            return DictRow(row)
        return row

    def fetchall(self):
        rows = self._cur.fetchall()
        return [DictRow(r) if isinstance(r, dict) else r for r in rows]

    @property
    def lastrowid(self):
        return self._lastrowid


class DictRow:
    def __init__(self, data):
        self._data = data

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self._data.values())[key]
        return self._data[key]

    def __contains__(self, key):
        return key in self._data

    def get(self, key, default=None):
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()


_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS clients (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    tax_id TEXT,
    phone TEXT,
    email TEXT,
    telegram_chat_id TEXT,
    client_code TEXT UNIQUE,
    score_color TEXT DEFAULT 'gray',
    score_value INTEGER DEFAULT 0,
    notes TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS invoices (
    id SERIAL PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    invoice_type TEXT NOT NULL DEFAULT 'gelen',
    invoice_date TEXT,
    amount REAL,
    kdv_amount REAL,
    kdv_rate REAL,
    total_amount REAL,
    counterparty_name TEXT,
    counterparty_tax_id TEXT,
    description TEXT,
    photo_path TEXT,
    source TEXT DEFAULT 'manual',
    receipt_no TEXT,
    is_stopaj INTEGER DEFAULT 0,
    stopaj_rate REAL DEFAULT 0,
    status TEXT DEFAULT 'active',
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS tax_calendar (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    day_of_month INTEGER NOT NULL,
    months TEXT NOT NULL DEFAULT '1,2,3,4,5,6,7,8,9,10,11,12',
    reminder_days_before INTEGER DEFAULT 3,
    is_active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reminders (
    id SERIAL PRIMARY KEY,
    client_id INTEGER REFERENCES clients(id),
    reminder_type TEXT NOT NULL,
    message TEXT,
    sent_at TEXT,
    status TEXT DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS risk_checks (
    id SERIAL PRIMARY KEY,
    tax_id TEXT NOT NULL,
    company_name TEXT,
    check_date TIMESTAMP DEFAULT NOW(),
    is_efatura INTEGER,
    risk_level TEXT DEFAULT 'unknown',
    notes TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    tax_id TEXT,
    phone TEXT,
    email TEXT,
    telegram_chat_id TEXT,
    client_code TEXT UNIQUE,
    score_color TEXT DEFAULT 'gray',
    score_value INTEGER DEFAULT 0,
    notes TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL,
    invoice_type TEXT NOT NULL DEFAULT 'gelen',
    invoice_date TEXT,
    amount REAL,
    kdv_amount REAL,
    kdv_rate REAL,
    total_amount REAL,
    counterparty_name TEXT,
    counterparty_tax_id TEXT,
    description TEXT,
    photo_path TEXT,
    source TEXT DEFAULT 'manual',
    receipt_no TEXT,
    is_stopaj INTEGER DEFAULT 0,
    stopaj_rate REAL DEFAULT 0,
    status TEXT DEFAULT 'active',
    created_at TEXT DEFAULT (datetime('now')),
    FOREIGN KEY (client_id) REFERENCES clients(id)
);

CREATE TABLE IF NOT EXISTS tax_calendar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    day_of_month INTEGER NOT NULL,
    months TEXT NOT NULL DEFAULT '1,2,3,4,5,6,7,8,9,10,11,12',
    reminder_days_before INTEGER DEFAULT 3,
    is_active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER,
    reminder_type TEXT NOT NULL,
    message TEXT,
    sent_at TEXT,
    status TEXT DEFAULT 'pending',
    FOREIGN KEY (client_id) REFERENCES clients(id)
);

CREATE TABLE IF NOT EXISTS risk_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tax_id TEXT NOT NULL,
    company_name TEXT,
    check_date TEXT DEFAULT (datetime('now')),
    is_efatura INTEGER,
    risk_level TEXT DEFAULT 'unknown',
    notes TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def init_db():
    conn = get_db()
    if _USE_PG:
        conn.executescript(_PG_SCHEMA)
    else:
        conn.executescript(_SQLITE_SCHEMA)
    try:
        conn.execute("ALTER TABLE invoices ADD COLUMN receipt_no TEXT")
        conn.commit()
    except Exception:
        conn.rollback()
    try:
        conn.execute("UPDATE invoices SET is_stopaj=0 WHERE stopaj_rate=0 AND is_stopaj=1")
        conn.commit()
    except Exception:
        conn.rollback()
    _seed_tax_calendar(conn)
    _seed_demo_user(conn)
    conn.commit()
    conn.close()


def _seed_tax_calendar(conn):
    count = conn.execute("SELECT COUNT(*) FROM tax_calendar").fetchone()[0]
    if count > 0:
        return
    entries = [
        ("KDV Beyannamesi", "Aylık KDV beyannamesi", 28, "1,2,3,4,5,6,7,8,9,10,11,12", 3),
        ("Muhtasar ve Prim Hizmet Beyannamesi", "Aylık stopaj ve SGK prim bildirimi", 28, "1,2,3,4,5,6,7,8,9,10,11,12", 3),
        ("Ba-Bs Formu", "Aylık alış/satış bildirim formu", 28, "1,2,3,4,5,6,7,8,9,10,11,12", 3),
        ("SGK Prim Bildirge", "Aylık SGK prim bildirimi", 26, "1,2,3,4,5,6,7,8,9,10,11,12", 3),
        ("Geçici Vergi Beyannamesi (1. Dönem)", "Ocak-Mart dönemi", 17, "5", 5),
        ("Geçici Vergi Beyannamesi (2. Dönem)", "Nisan-Haziran dönemi", 17, "8", 5),
        ("Geçici Vergi Beyannamesi (3. Dönem)", "Temmuz-Eylül dönemi", 17, "11", 5),
        ("Geçici Vergi Beyannamesi (4. Dönem)", "Ekim-Aralık dönemi", 17, "2", 5),
        ("Gelir Vergisi Beyannamesi", "Yıllık gelir vergisi", 31, "3", 7),
        ("Kurumlar Vergisi Beyannamesi", "Yıllık kurumlar vergisi", 30, "4", 7),
        ("Yıllık E-defter Berat", "E-defter beratları yükleme", 15, "1,2,3,4,5,6,7,8,9,10,11,12", 3),
    ]
    for name, desc, day, months, reminder in entries:
        conn.execute(
            "INSERT INTO tax_calendar (name, description, day_of_month, months, reminder_days_before) VALUES (?,?,?,?,?)",
            (name, desc, day, months, reminder),
        )


def _seed_demo_user(conn):
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if count > 0:
        return
    conn.execute(
        "INSERT INTO users (username, password_hash, full_name) VALUES (?,?,?)",
        ("demo", generate_password_hash("demo123"), "Demo Mali Müşavir"),
    )
