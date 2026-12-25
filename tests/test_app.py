"""Synthetic data only."""
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import audit, db
from app.cli import create_user
from app.main import create_app

PASSWORD = "synthetic-test-pass"
CASE = dict(case_ref="SC-TEST-001", matter="Sample matter", organisation="Sample Org",
            holder_name="Sample Person", holder_number="+91 90000 00000",
            scope_chats="Sample group", scope_from="2026-09-01", scope_to="2026-11-30")
CONFIRM = ["present", "explained", "informed", "signed"]
PDF = ("c.pdf", b"%PDF-1.4 synthetic", "application/pdf")


@pytest.fixture
def client(tmp_path):
    create_user(tmp_path, "examiner", PASSWORD)
    c = TestClient(create_app(tmp_path), base_url="https://testserver")
    c.data = tmp_path
    return c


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


@pytest.mark.parametrize("path", ["/", "/cases/new", "/cases/1", "/audit"])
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
    with db.connect(client.data) as con:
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
    assert not list((client.data / "consent").iterdir())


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
    with db.connect(client.data) as con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("DELETE FROM audit")
    with db.connect(client.data) as con:
        con.execute("DROP TRIGGER audit_no_update")
        con.execute("UPDATE audit SET actor = 'someone-else'")
        assert not audit.verify(con)
