"""Synthetic data only."""
import ast
import importlib
import os
import re
import sqlite3
import sys
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import audit
from app.cli import create_user
from app.db import Database
from app.main import create_app

PASSWORD = "synthetic-test-pass"
CASE = dict(case_ref="SC-TEST-001", matter="Sample matter", organisation="Sample Org",
            holder_name="Sample Person", holder_number="+91 90000 00000",
            scope_chats="Sample group", scope_from="2026-09-01", scope_to="2026-11-30")
CONFIRM = ["present", "explained", "informed", "signed"]
PDF = ("c.pdf", b"%PDF-1.4 synthetic", "application/pdf")


@pytest.fixture
def database(tmp_path):
    """SQLite by default. Set TEST_DATABASE_URL to run on a throwaway Postgres database."""
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        with psycopg.connect(url) as con:
            con.execute("DROP TABLE IF EXISTS reset_links, registrations, demo_requests, payment_orders, case_exports, exports, organisations, media, exclusions, case_triggers, cloud_consents, case_members, settings, ai_findings, ai_runs, audit, messages, imports, consents, sessions, cases, users")
    return Database(url, tmp_path)


@pytest.fixture
def client(database):
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database), base_url="https://testserver")
    c.database = database
    return c


def count(client, table):
    with client.database.connect() as con:
        return con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def login(client, password=PASSWORD):
    return client.post("/login", data={"username": "examiner", "password": password},
                       follow_redirects=False)


def csrf(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/").text)[1]


def make_case(client, **over):
    return client.post("/cases", data=CASE | {"csrf": csrf(client)} | over, follow_redirects=False)


def consent(client, url, confirm=CONFIRM, file=PDF):
    return client.post(url + "/consent", follow_redirects=False, files={"form_file": file},
                       data={"csrf": csrf(client), "legal_basis": "Written consent",
                             "witness": "Sample Witness", "confirm": confirm})


@pytest.mark.parametrize("path", ["/cases", "/cases/new", "/cases/1", "/audit"])
def test_pages_need_login(client, path):
    r = client.get(path, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/login")


def test_login_sets_protected_cookie(client):
    cookie = login(client).headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "secure", "samesite=strict"))


def test_account_locks_after_five_failures(client):
    for _ in range(5):
        assert login(client, "wrong-password-x").status_code == 401
    assert login(client).status_code == 401


def test_idle_session_expires(client):
    login(client)
    with client.database.connect() as con:
        con.execute("UPDATE sessions SET last_seen = 0")
    assert client.get("/", follow_redirects=False).status_code == 303


def test_logout_ends_session(client):
    login(client)
    token = dict(client.cookies)
    client.post("/logout", data={"csrf": csrf(client)})
    client.cookies.update(token)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_case_and_consent_are_recorded(client):
    login(client)
    url = make_case(client).headers["location"]
    assert consent(client, url).status_code == 303
    assert "Form SHA-256" in client.get(url).text
    assert consent(client, url).status_code == 409
    assert "Hash chain verified" in client.get("/audit").text


@pytest.mark.parametrize("kwargs", [{"confirm": CONFIRM[:3]},
                                    {"file": ("c.pdf", b"not a pdf", "application/pdf")}])
def test_incomplete_consent_is_refused(client, kwargs):
    login(client)
    url = make_case(client).headers["location"]
    assert consent(client, url, **kwargs).status_code == 400
    assert count(client, "consents") == 0


@pytest.mark.parametrize("over", [{"case_ref": "../x"}, {"scope_to": "2026-01-01"}, {"matter": " "}])
def test_bad_case_input_is_refused(client, over):
    login(client)
    assert make_case(client, **over).status_code == 400


def test_duplicate_case_id_is_refused(client):
    login(client)
    make_case(client)
    assert make_case(client).status_code == 400


def test_forged_requests_are_refused(client):
    login(client)
    assert make_case(client, csrf="wrong").status_code == 403
    r = client.post("/cases", data=CASE | {"csrf": csrf(client)},
                    headers={"origin": "https://attacker.example"})
    assert r.status_code == 403


def test_user_text_is_escaped(client):
    login(client)
    url = make_case(client, matter="<script>x</script>").headers["location"]
    assert "<script>x" not in client.get(url).text


def test_audit_log_is_append_only_and_tamper_evident(client):
    with pytest.raises((sqlite3.IntegrityError, psycopg.errors.RaiseException)):
        with client.database.connect() as con:
            con.execute("DELETE FROM audit")
    with client.database.connect() as con:
        if client.database.url:
            con.execute("DROP TRIGGER audit_guard ON audit")
        else:
            con.execute("DROP TRIGGER audit_no_update")
        con.execute("UPDATE audit SET actor = 'someone-else'")
        assert not audit.verify(con)


def test_first_user_comes_from_environment_only_once(database, monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", "first")
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    create_app(database)
    monkeypatch.setenv("ADMIN_USERNAME", "second")
    create_app(database)
    with database.connect() as con:
        assert [r["username"] for r in con.execute("SELECT username FROM users")] == ["first"]


def test_vercel_without_a_database_refuses_to_start(monkeypatch):
    for name in ("DATABASE_URL", "POSTGRES_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(RuntimeError):
        Database.from_env()


@pytest.mark.parametrize("env,expected", [
    ({}, "DATABASE_URL"),
    ({"VERCEL": "", "ADMIN_USERNAME": "a", "ADMIN_PASSWORD": "short"}, "ADMIN_PASSWORD")])
def test_missing_setup_is_explained_instead_of_crashing(monkeypatch, tmp_path, env, expected):
    for name in ("DATABASE_URL", "POSTGRES_URL", "ADMIN_USERNAME", "ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("PHOENIX_DATA", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    sys.modules.pop("index", None)
    response = TestClient(importlib.import_module("index").app).get("/login")
    assert response.status_code == 503 and expected in response.text
    sys.modules.pop("index", None)


def test_entry_point_assigns_app_at_top_level():
    """Vercel rejects the build otherwise."""
    tree = ast.parse((Path(__file__).parents[1] / "index.py").read_text())
    assert any(isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "app" for t in node.targets)
               for node in tree.body)


def person(name="ravi", **over):
    """What the Create user panel sends. The email is what they sign in with."""
    return {"first_name": "Ravi", "last_name": "K", "designation": "Sub Inspector", "department": "Sample Police",
            "state": "Telangana", "district": "Hyderabad", "phone": "9000000002",
            "email": f"{name}@department.example", "role": "examiner"} | over
