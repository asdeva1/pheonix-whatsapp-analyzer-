"""SQLite storage. One connection per request."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  csrf TEXT NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY, case_ref TEXT UNIQUE NOT NULL, matter TEXT NOT NULL,
  organisation TEXT NOT NULL, holder_name TEXT NOT NULL, holder_number TEXT NOT NULL,
  scope_chats TEXT NOT NULL, scope_from TEXT NOT NULL, scope_to TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS consents (
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), legal_basis TEXT NOT NULL,
  witness TEXT NOT NULL, file_name TEXT NOT NULL, file_sha256 TEXT NOT NULL,
  recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def init(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (data_dir / "consent").mkdir(exist_ok=True, mode=0o700)
    with connect(data_dir) as con:
        con.executescript(SCHEMA)


@contextmanager
def connect(data_dir: Path):
    con = sqlite3.connect(data_dir / "phoenix.db", timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:  # commit on success, roll back on error
            yield con
    finally:
        con.close()
