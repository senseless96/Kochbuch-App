"""SQLite-Datenbank: Schema und Hilfsfunktionen."""
import os
import sqlite3
from contextlib import contextmanager

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "kochbuch.db")
IMAGE_DIR = os.path.join(DATA_DIR, "images")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS recipes (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    image TEXT NOT NULL DEFAULT '',
    servings INTEGER NOT NULL DEFAULT 2,
    prep_minutes INTEGER,
    protein TEXT NOT NULL DEFAULT 'vegetarisch',
    carb TEXT NOT NULL DEFAULT 'sonstiges',
    cuisine TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    steps TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    exclude_from_plan INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY,
    recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0,
    amount REAL,
    unit TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    aisle TEXT NOT NULL DEFAULT 'Sonstiges'
);
CREATE INDEX IF NOT EXISTS idx_ingredients_recipe ON ingredients(recipe_id);

CREATE TABLE IF NOT EXISTS ratings (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    stars INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
    PRIMARY KEY (user_id, recipe_id)
);

CREATE TABLE IF NOT EXISTS plan_days (
    day TEXT PRIMARY KEY,               -- ISO-Datum
    recipe_id INTEGER REFERENCES recipes(id) ON DELETE SET NULL,
    servings INTEGER NOT NULL DEFAULT 2,
    locked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    amount REAL,
    unit TEXT NOT NULL DEFAULT '',
    aisle TEXT NOT NULL DEFAULT 'Sonstiges',
    detail TEXT NOT NULL DEFAULT '',
    checked INTEGER NOT NULL DEFAULT 0,
    manual INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Einträge, die lokal gelöscht wurden und noch aus Home Assistant entfernt werden müssen
CREATE TABLE IF NOT EXISTS ha_tombstones (
    uid TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


MIGRATIONS = [
    # (Tabelle, Spalte, Definition)
    ("shopping_items", "ha_uid", "TEXT"),            # ID des Eintrags in Home Assistant / Alexa
    ("shopping_items", "synced_checked", "INTEGER"),  # Stand beim letzten Abgleich
    ("shopping_items", "synced_summary", "TEXT"),
    ("shopping_items", "ha_pending_at", "REAL"),      # an Alexa gesendet, aber noch nicht wiedergefunden
    ("shopping_items", "sources", "TEXT"),            # JSON: Anteile pro Plantag [{d, t, a}]
]


def init_db() -> None:
    os.makedirs(IMAGE_DIR, exist_ok=True)
    with get_db() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        for table, col, definition in MIGRATIONS:
            cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def get_setting(db, key: str, default: str | None = None) -> str | None:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
