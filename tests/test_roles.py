"""Roles, case access, passwords, upgrade of an old database, and the case report."""
import re
import sqlite3
import time

from fastapi.testclient import TestClient

from app import audit
from app.cli import create_user
from app.db import Database
from app.main import create_app
from test_app import CASE, CONFIRM, PASSWORD, PDF, client, database, login, make_case, person  # noqa: F401

TEMP, OWN = "temporary-pass-123", "examiners-own-pass-1"
RAVI = "ravi@department.example"   # accounts made in the panel sign in by email


def token(c):
    return re.search(r'name="csrf" value="([^"]+)"', c.get("/account").text)[1]


def browser(client, name, password):
    other = TestClient(client.app, base_url="https://testserver")
    other.post("/login", data={"username": name, "password": password})
    return other


def add_examiner(client, name="ravi"):
    login(client)
    return client.post("/users", data={"csrf": token(client), "password": TEMP} | person(name), follow_redirects=False)


def examiner(client, name="ravi"):
    """A second user who has already replaced the temporary password."""
    add_examiner(client, name)
    c = browser(client, f"{name}@department.example", TEMP)
    c.post("/account/password", data={"csrf": token(c), "current": TEMP, "password": OWN, "repeat": OWN})
    return c


def test_temporary_password_must_be_changed_first(client):
    assert add_examiner(client).status_code == 303
    ravi = browser(client, RAVI, TEMP)
    assert ravi.get("/", follow_redirects=False).headers["location"] == "/account"
    ravi.post("/account/password", data={"csrf": token(ravi), "current": "wrong-wrong-wrong",
                                         "password": OWN, "repeat": OWN})
    assert ravi.get("/", follow_redirects=False).status_code == 303
    ravi.post("/account/password", data={"csrf": token(ravi), "current": TEMP, "password": OWN, "repeat": OWN})
    assert ravi.get("/", follow_redirects=False).status_code == 200
    assert browser(client, RAVI, TEMP).get("/cases", follow_redirects=False).headers["location"] == "/login"


def test_examiner_sees_only_own_and_assigned_cases(client):
    ravi = examiner(client)
    case = make_case(client).headers["location"]
    assert "SC-TEST-001" not in ravi.get("/").text
    for path in ("", "/messages", "/ai", "/link", "/report"):
        assert ravi.get(case + path).status_code == 404, path
    client.post(case + "/members", data={"csrf": token(client), "username": RAVI})
    assert "SC-TEST-001" in ravi.get("/").text
    assert ravi.get(case).status_code == 200
    client.post(case + "/members", data={"csrf": token(client), "username": RAVI, "remove": "yes"})
    assert ravi.get(case).status_code == 404
    mine = ravi.post(
        "/cases", data={**CASE, "case_ref": "SC-RAVI-001", "csrf": token(ravi)},
        follow_redirects=False)
    assert ravi.get(mine.headers["location"]).status_code == 200


def test_only_admin_manages_users_cases_and_audit(client):
    ravi = examiner(client)
    case = make_case(client).headers["location"]
    assert ravi.get("/users").status_code == 403
    assert ravi.get("/audit").status_code == 403
    assert ravi.post("/users", data={"csrf": token(ravi), "username": "x", "full_name": "",
                                     "role": "admin", "password": TEMP}).status_code == 403
    assert ravi.post(case + "/members", data={"csrf": token(ravi), "username": RAVI}).status_code in (403, 404)
    assert client.get("/users").status_code == 200


def test_disabled_user_is_signed_out_and_admin_cannot_disable_self(client):
    ravi = examiner(client)
    client.post(f"/users/{RAVI}/active", data={"csrf": token(client), "active": "no"})
    assert ravi.get("/", follow_redirects=False).headers["location"] == "/login"
    assert browser(client, RAVI, OWN).get("/cases", follow_redirects=False).status_code == 303
    assert client.post("/users/examiner/active",
                       data={"csrf": token(client), "active": "no"}).status_code == 400
    assert client.get("/users").status_code == 200


def test_old_database_is_upgraded_and_first_user_becomes_admin(tmp_path):
    con = sqlite3.connect(tmp_path / "phoenix.db")
    con.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
        pw_hash TEXT NOT NULL, failed INTEGER NOT NULL DEFAULT 0, locked_until DOUBLE PRECISION NOT NULL DEFAULT 0);
        INSERT INTO users (username, pw_hash) VALUES ('first','x$y'), ('second','x$y');""")
    con.commit()
    con.close()
    old = Database(None, tmp_path)
    old.init()
    old.init()  # safe to repeat
    with old.connect() as con:
        rows = con.execute("SELECT username, role, active, must_change FROM users ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("first", "admin", 1, 0), ("second", "examiner", 1, 0)]


def test_report_has_only_confirmed_findings_with_their_messages(client, database):
    login(client)
    case = make_case(client).headers["location"]
    assert client.get(case + "/report").status_code == 409  # no consent yet
    client.post(case + "/consent", data={"csrf": token(client), "legal_basis": "Written consent",
                                         "witness": "Witness One", "confirm": CONFIRM},
                files={"form_file": PDF})
    chat = "01/10/2026, 10:00 - Asha: పంపాను 5000 rupees\n01/10/2026, 10:01 - Bala: <script>x</script>\n"
    client.post(case + "/imports", data={"csrf": token(client), "chat_name": "Sample group",
                                         "date_order": "dmy", "in_scope": "yes"},
                files={"export_file": ("c.txt", chat.encode(), "text/plain")})
    with database.connect() as con:
        first = con.execute("SELECT id FROM messages ORDER BY id").fetchone()["id"]
        run = con.execute("INSERT INTO ai_runs (case_id, chat, question, model, prompt_version, status, "
                          "created_by, created_at) VALUES (1,0,'money','m','1','done','examiner','t') "
                          "RETURNING id").fetchall()[0]["id"]
        for text, verdict in (("Money was sent", "confirmed"), ("Rejected idea", "rejected"), ("Unchecked idea", "")):
            con.execute("INSERT INTO ai_findings (run_id, finding, message_ids, verdict) VALUES (?,?,?,?)",
                        (run, text, f"[{first}]", verdict))
    page = client.get(case + "/report")
    assert page.status_code == 200
    for wanted in ("Smartclues Technologies", "Money was sent", "పంపాను", "SC-TEST-001", "Witness One", "1 not reviewed"):
        assert wanted in page.text, wanted
    assert "Rejected idea" not in page.text and "Unchecked idea" not in page.text
    reference = re.search(r"Report reference \(SHA-256\): <code>([0-9a-f]{64})", page.text)[1]
    with database.connect() as con:
        logged = con.execute("SELECT detail FROM audit WHERE action = 'report.generated'").fetchone()
        assert reference in logged["detail"] and audit.verify(con)


def test_setting_up_does_not_wait_on_a_reader(client, database):
    """On Postgres a schema change waits for every open transaction, which would hang the app."""
    with database.connect() as reader:
        reader.execute("SELECT id FROM users LIMIT 1").fetchall()
        started = time.monotonic()
        Database(database.url, database.path.parent if database.path else None).init()
        assert time.monotonic() - started < 3
