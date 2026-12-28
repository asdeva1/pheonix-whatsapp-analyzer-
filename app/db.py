"""Storage: Postgres when DATABASE_URL is set, otherwise a local SQLite file.

SQL is written with ? placeholders and works on both. One connection per request.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

TABLES = """
CREATE TABLE IF NOT EXISTS organisations (
  id {id}, name TEXT UNIQUE NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS users (
  id {id}, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  failed INTEGER NOT NULL DEFAULT 0, locked_until DOUBLE PRECISION NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  csrf TEXT NOT NULL, last_seen DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS cases (
  id {id}, case_ref TEXT NOT NULL, matter TEXT NOT NULL,
  organisation TEXT NOT NULL, holder_name TEXT NOT NULL, holder_number TEXT NOT NULL,
  scope_chats TEXT NOT NULL, scope_from TEXT NOT NULL, scope_to TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at TEXT NOT NULL, org_id INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS case_members (
  case_id INTEGER NOT NULL REFERENCES cases(id), user_id INTEGER NOT NULL REFERENCES users(id),
  PRIMARY KEY (case_id, user_id));
CREATE TABLE IF NOT EXISTS consents (
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), legal_basis TEXT NOT NULL,
  witness TEXT NOT NULL, file_data {blob} NOT NULL, file_sha256 TEXT NOT NULL,
  recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS imports (
  id {id}, case_id INTEGER NOT NULL REFERENCES cases(id), chat_name TEXT NOT NULL,
  file_name TEXT NOT NULL, file_sha256 TEXT NOT NULL, date_order TEXT NOT NULL,
  found INTEGER NOT NULL, kept INTEGER NOT NULL, imported_by TEXT NOT NULL,
  imported_at TEXT NOT NULL, UNIQUE (case_id, file_sha256));
CREATE TABLE IF NOT EXISTS messages (
  id {id}, import_id INTEGER NOT NULL REFERENCES imports(id),
  case_id INTEGER NOT NULL REFERENCES cases(id), seq INTEGER NOT NULL, sent_at TEXT NOT NULL,
  sender TEXT NOT NULL, body TEXT NOT NULL, kind TEXT NOT NULL, sha256 TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_by_case ON messages (case_id, sent_at);
CREATE TABLE IF NOT EXISTS ai_runs (
  id {id}, case_id INTEGER NOT NULL REFERENCES cases(id), chat INTEGER NOT NULL,
  question TEXT NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL, status TEXT NOT NULL,
  parts INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, messages INTEGER NOT NULL DEFAULT 0,
  dropped INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS ai_findings (
  id {id}, run_id INTEGER NOT NULL REFERENCES ai_runs(id), finding TEXT NOT NULL,
  message_ids TEXT NOT NULL, verdict TEXT NOT NULL DEFAULT '', reviewed_by TEXT NOT NULL DEFAULT '',
  reviewed_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS ai_reports (
  run_id INTEGER PRIMARY KEY REFERENCES ai_runs(id), body TEXT NOT NULL, model TEXT NOT NULL,
  findings_sha TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS media (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id), case_id INTEGER NOT NULL REFERENCES cases(id),
  name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, data {blob});
CREATE TABLE IF NOT EXISTS copy_jobs (
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), state TEXT NOT NULL, total INTEGER NOT NULL,
  done INTEGER NOT NULL DEFAULT 0, copied INTEGER NOT NULL DEFAULT 0, bytes DOUBLE PRECISION NOT NULL DEFAULT 0,
  started_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL,
  unlinked INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS exclusions (
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), names TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS case_triggers (
  case_id INTEGER NOT NULL REFERENCES cases(id), name TEXT NOT NULL, words TEXT NOT NULL,
  active INTEGER NOT NULL, PRIMARY KEY (case_id, name));
CREATE TABLE IF NOT EXISTS cloud_consents (
  case_id INTEGER PRIMARY KEY REFERENCES cases(id), recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (
  name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exports (
  id {id}, case_id INTEGER NOT NULL REFERENCES cases(id), import_id INTEGER NOT NULL REFERENCES imports(id),
  file_name TEXT NOT NULL, sha256 TEXT NOT NULL, size DOUBLE PRECISION NOT NULL, messages INTEGER NOT NULL,
  files TEXT NOT NULL, scope TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chat_exclusions (
  import_id INTEGER PRIMARY KEY REFERENCES imports(id), case_id INTEGER NOT NULL REFERENCES cases(id),
  reason TEXT NOT NULL, excluded_by TEXT NOT NULL, excluded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS credit_ledger (
  id {id}, org_id INTEGER NOT NULL REFERENCES organisations(id), amount INTEGER NOT NULL,
  included INTEGER NOT NULL, what TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', made_by TEXT NOT NULL DEFAULT '',
  made_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS topup_requests (
  id {id}, org_id INTEGER NOT NULL REFERENCES organisations(id), rupees INTEGER NOT NULL,
  credits INTEGER NOT NULL, asked_by TEXT NOT NULL, asked_at TEXT NOT NULL, done_by TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS case_exports (
  id {id}, case_id INTEGER NOT NULL REFERENCES cases(id), file_name TEXT NOT NULL, sha256 TEXT NOT NULL,
  size DOUBLE PRECISION NOT NULL, chat_ids TEXT NOT NULL, media_ids TEXT NOT NULL, created_by TEXT NOT NULL,
  created_at TEXT NOT NULL, downloaded_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payment_orders (
  id {id}, user_id INTEGER NOT NULL REFERENCES users(id), org_id INTEGER NOT NULL REFERENCES organisations(id),
  rupees INTEGER NOT NULL, total_paise INTEGER NOT NULL, credits INTEGER NOT NULL, method TEXT NOT NULL,
  reference TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', payment_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, created_at TEXT NOT NULL, paid_at TEXT NOT NULL DEFAULT '', made_by TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS demo_requests (
  id {id}, name TEXT NOT NULL, designation TEXT NOT NULL, agency TEXT NOT NULL, email TEXT NOT NULL,
  phone TEXT NOT NULL, city TEXT NOT NULL, message TEXT NOT NULL, created DOUBLE PRECISION NOT NULL,
  created_at TEXT NOT NULL, handled_by TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS registrations (
  id {id}, first_name TEXT NOT NULL, last_name TEXT NOT NULL, designation TEXT NOT NULL,
  department TEXT NOT NULL, state TEXT NOT NULL, district TEXT NOT NULL, phone TEXT NOT NULL,
  email TEXT NOT NULL, pw_hash TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
  failed INTEGER NOT NULL DEFAULT 0, locked_until DOUBLE PRECISION NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', created DOUBLE PRECISION NOT NULL,
  created_at TEXT NOT NULL, decided_by TEXT NOT NULL DEFAULT '', decided_at TEXT NOT NULL DEFAULT '',
  user_id INTEGER REFERENCES users(id));
CREATE TABLE IF NOT EXISTS reset_links (
  user_id INTEGER PRIMARY KEY REFERENCES users(id), token_hash TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL,
  made_by TEXT NOT NULL, made_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
"""

SQLITE_GUARDS = """
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""

# Columns added after the first release, for databases that already exist.
NEW_COLUMNS = {
    "organisations": {"plan": "TEXT NOT NULL DEFAULT 'payg'", "granted_month": "TEXT NOT NULL DEFAULT ''"},
    "users": {
        "role": "TEXT NOT NULL DEFAULT 'examiner'", "full_name": "TEXT NOT NULL DEFAULT ''",
        "active": "INTEGER NOT NULL DEFAULT 1", "must_change": "INTEGER NOT NULL DEFAULT 0",
        "reset_requested": "TEXT NOT NULL DEFAULT ''", "reset_note": "TEXT NOT NULL DEFAULT ''", "email": "TEXT NOT NULL DEFAULT ''",
        "org_id": "INTEGER NOT NULL DEFAULT 1", "platform": "INTEGER NOT NULL DEFAULT 0",
        "plan": "TEXT NOT NULL DEFAULT 'payg'", "granted_month": "TEXT NOT NULL DEFAULT ''"},
    "cases": {"org_id": "INTEGER NOT NULL DEFAULT 1"},
    "credit_ledger": {"user_id": "INTEGER NOT NULL DEFAULT 0", "prev_hash": "TEXT NOT NULL DEFAULT ''",
                      "hash": "TEXT NOT NULL DEFAULT ''"},
    "topup_requests": {"user_id": "INTEGER NOT NULL DEFAULT 0"},
    "media": {"deleted_at": "TEXT NOT NULL DEFAULT ''"},
    "sessions": {"remember_until": "DOUBLE PRECISION NOT NULL DEFAULT 0"},
    "ai_runs": {
        "engine": "TEXT NOT NULL DEFAULT 'local'", "mode": "TEXT NOT NULL DEFAULT 'full'",
        "selected": "INTEGER NOT NULL DEFAULT 0", "media_read": "INTEGER NOT NULL DEFAULT 0",
        "media_skipped": "INTEGER NOT NULL DEFAULT 0", "terms": "TEXT NOT NULL DEFAULT ''",
        "max_messages": "INTEGER NOT NULL DEFAULT 0", "matched": "INTEGER NOT NULL DEFAULT 0",
        "started_at": "TEXT NOT NULL DEFAULT ''"}}
# Someone must be able to manage users: the oldest account, if nobody is admin yet.
FIRST_ADMIN = ("UPDATE users SET role = 'admin' WHERE id = (SELECT MIN(id) FROM users) "
               "AND NOT EXISTS (SELECT 1 FROM users WHERE role = 'admin')")

# The first agency is the company that runs the service, and its oldest admin manages the other agencies.
FIRST_ORG = ("INSERT INTO organisations (name) SELECT 'Smartclues Technologies LLP' "
             "WHERE NOT EXISTS (SELECT 1 FROM organisations)")
FIRST_PLATFORM = ("UPDATE users SET platform = 1 WHERE id = (SELECT MIN(id) FROM users WHERE role = 'admin' "
                  "AND org_id = 1) AND NOT EXISTS (SELECT 1 FROM users WHERE platform = 1)")
# A case number is unique inside one agency, not across the service.
ONE_EMAIL = "CREATE UNIQUE INDEX IF NOT EXISTS users_email ON users (email) WHERE email <> ''"
ONE_PAYMENT = "CREATE UNIQUE INDEX IF NOT EXISTS orders_payment ON payment_orders (payment_id) WHERE payment_id <> ''"
# Ledger entries are written once. The only change allowed is sealing an entry from before entries were hashed.
SQLITE_LEDGER_GUARDS = """
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON credit_ledger WHEN OLD.hash <> ''
  BEGIN SELECT RAISE(ABORT, 'credit ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON credit_ledger
  BEGIN SELECT RAISE(ABORT, 'credit ledger is append-only'); END;
"""
POSTGRES_LEDGER_GUARDS = """
CREATE OR REPLACE FUNCTION ledger_readonly() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN
    IF TG_OP = 'DELETE' OR OLD.hash <> '' THEN RAISE EXCEPTION 'credit ledger is append-only'; END IF;
    RETURN NEW;
  END $$;
CREATE OR REPLACE TRIGGER ledger_guard BEFORE UPDATE OR DELETE ON credit_ledger
  FOR EACH ROW EXECUTE FUNCTION ledger_readonly();
"""
CASE_REFS = "CREATE UNIQUE INDEX IF NOT EXISTS cases_by_org_ref ON cases (org_id, case_ref)"

POSTGRES_GUARDS = """
CREATE OR REPLACE FUNCTION audit_readonly() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN RAISE EXCEPTION 'audit log is append-only'; END $$;
CREATE OR REPLACE TRIGGER audit_guard BEFORE UPDATE OR DELETE ON audit
  FOR EACH ROW EXECUTE FUNCTION audit_readonly();
"""


class SetupError(RuntimeError):
    """The deployment is missing configuration. The message is safe to show."""


class Postgres:
    """Gives a psycopg connection the small interface the app uses from sqlite3."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        return self.raw.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self.raw.commit()

    def executemany(self, sql, rows):
        with self.raw.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows)


class Database:
    def __init__(self, url: str | None = None, data_dir: Path | None = None):
        self.url = url
        self.data_dir = Path(data_dir or "data")
        self.path = None if url else self.data_dir / "phoenix.db"

    @classmethod
    def from_env(cls):
        url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        if not url and os.environ.get("VERCEL"):
            raise SetupError("No database is connected. Add a Postgres database so that DATABASE_URL "
                             "is set, then redeploy.")
        return cls(url, os.environ.get("PHOENIX_DATA"))

    @contextmanager
    def connect(self):
        """Commits on success and rolls back on error."""
        if self.url:
            import psycopg
            from psycopg.rows import dict_row
            with psycopg.connect(self.url, row_factory=dict_row, connect_timeout=10,
                                 prepare_threshold=None) as raw:
                yield Postgres(raw)
            return
        con = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            with con:
                yield con
        finally:
            con.close()

    def init(self) -> None:
        if self.url:
            with self.connect() as con:
                lock(con)  # several instances can start at once
                con.raw.execute(TABLES.format(
                    id="INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY", blob="BYTEA"))
                # both statements below lock their table, so run them only when something is missing
                if not con.execute("SELECT 1 AS x FROM pg_trigger WHERE tgname = 'audit_guard' "
                                   "AND tgrelid = 'audit'::regclass").fetchone():
                    con.raw.execute(POSTGRES_GUARDS)
                for table, columns in NEW_COLUMNS.items():
                    have = {row["column_name"] for row in con.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = ?", (table,)).fetchall()}
                    for name, kind in columns.items():
                        if name not in have:
                            con.raw.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                if not con.execute("SELECT 1 AS x FROM pg_trigger WHERE tgname = 'ledger_guard' "
                                   "AND tgrelid = 'credit_ledger'::regclass").fetchone():
                    con.raw.execute(POSTGRES_LEDGER_GUARDS)
                con.execute(ONE_PAYMENT)
                con.raw.execute("ALTER TABLE cases DROP CONSTRAINT IF EXISTS cases_case_ref_key")
                for statement in (CASE_REFS, ONE_EMAIL, FIRST_ADMIN, FIRST_ORG, FIRST_PLATFORM):
                    con.execute(statement)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as con:
            con.executescript(TABLES.format(id="INTEGER PRIMARY KEY", blob="BLOB"))
            con.executescript(SQLITE_GUARDS)
            lock(con)
            for table, columns in NEW_COLUMNS.items():
                have = {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}
                for name, kind in columns.items():
                    if name not in have:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self._unique_per_agency()
        with self.connect() as con:
            con.executescript(SQLITE_LEDGER_GUARDS)
            con.execute(ONE_PAYMENT)
            for statement in (CASE_REFS, ONE_EMAIL, FIRST_ADMIN, FIRST_ORG, FIRST_PLATFORM):
                con.execute(statement)

    def _unique_per_agency(self) -> None:
        """Older SQLite databases made case numbers unique everywhere, which only a rebuild of the table undoes."""
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            made = con.execute("SELECT sql FROM sqlite_master WHERE name = 'cases'").fetchone()[0]
            if "case_ref TEXT UNIQUE" not in made:
                return
            con.execute("PRAGMA foreign_keys = OFF")   # other tables keep pointing at "cases"
            con.execute("BEGIN IMMEDIATE")
            made = made.replace("case_ref TEXT UNIQUE", "case_ref TEXT", 1)
            con.execute(made.replace("cases", "cases_new", 1))
            con.execute("INSERT INTO cases_new SELECT * FROM cases")
            con.execute("DROP TABLE cases")
            con.execute("ALTER TABLE cases_new RENAME TO cases")
            if con.execute("PRAGMA foreign_key_check").fetchall():
                raise SetupError("The database could not be upgraded. Restore the last backup.")
            con.execute("COMMIT")
        finally:
            con.close()


def lock(con) -> None:
    """Make writers take turns until this transaction ends."""
    if isinstance(con, Postgres):
        con.execute("SELECT pg_advisory_xact_lock(727001)")
    elif not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
