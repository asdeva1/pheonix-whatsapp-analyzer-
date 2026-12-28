"""Credits belong to the person who paid, and the ledger cannot be edited unnoticed. Synthetic data only."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import credits
from app.main import create_app
from test_app import count, csrf, database, make_case  # noqa: F401
from test_credits import NEW, TEMP, analyse, balance, cloud, give, ready, site  # noqa: F401


def colleague(owner, north, name="ravi@example.test"):
    """A second examiner in the north agency."""
    north.post("/users", data={"csrf": csrf(north), "first_name": "Ravi", "last_name": "K", "designation": "Examiner",
                               "department": "Cyber", "state": "Telangana", "district": "Central",
                               "phone": "9000000001", "email": name, "role": "examiner", "password": TEMP})
    c = TestClient(north.app, base_url="https://testserver")
    c.database = north.database
    c.post("/login", data={"username": name, "password": TEMP})
    c.post("/account/password", data={"csrf": csrf(c), "current": TEMP, "password": NEW, "repeat": NEW})
    return c


def uid(c, name):
    with c.database.connect() as con:
        return con.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()["id"]


def test_one_persons_credits_cannot_be_spent_by_another(site):
    owner, north = site
    ravi = colleague(owner, north)
    give(owner, 500)   # to north
    refused = analyse(ravi, ready(ravi, "R-1"))
    assert refused.status_code == 400 and count(ravi, "ai_runs") == 0
    assert balance(north) == 500 and balance(ravi, uid(ravi, "ravi@example.test")) == 0


def test_the_owner_has_no_way_to_take_or_move_credits(site):
    owner, north = site
    give(owner, 500)
    for amount in ("-100", "0"):
        assert give(owner, amount).status_code in (400, 422)
    assert owner.post("/platform/2/credits", data={"csrf": csrf(owner), "credits": 5}).status_code in (404, 405)
    assert balance(north) == 500


def test_a_bank_transfer_needs_a_reference(site):
    owner, north = site
    r = owner.post("/platform/users/2/transfer", data={"csrf": csrf(owner), "rupees": "500", "reference": " "})
    assert r.status_code == 400 and balance(north) == 0
    assert north.post("/platform/users/2/transfer",
                      data={"csrf": csrf(north), "rupees": "500", "reference": "x"}).status_code == 403


def test_the_ledger_refuses_edits_and_shows_tampering(site):
    owner, north = site
    give(owner, 500)
    with north.database.connect() as con:
        assert credits.verify(con)
    for sql in ("UPDATE credit_ledger SET amount = 9000", "DELETE FROM credit_ledger"):
        with pytest.raises(sqlite3.DatabaseError):
            with north.database.connect() as con:
                con.execute(sql)
    with north.database.connect() as con:   # someone with the server removes the guard first
        con.execute("DROP TRIGGER ledger_no_update")
        con.execute("UPDATE credit_ledger SET amount = 9000")
        assert not credits.verify(con)


def test_old_agency_balances_move_to_the_agency_admin(site):
    owner, north = site
    with north.database.connect() as con:
        con.execute("INSERT INTO credit_ledger (org_id, amount, included, what, made_at) "
                    "VALUES (2, 700, 0, 'Old top-up', '2026-12-01T00:00:00')")
        con.execute("UPDATE organisations SET plan = 'examiner' WHERE id = 2")
        con.execute("DELETE FROM settings WHERE name = 'wallet_moved'")   # as a database from before
    create_app(north.database)
    create_app(north.database)   # twice must change nothing
    assert balance(north) == 700 + 300
    with north.database.connect() as con:
        assert credits.verify(con)


def test_the_owner_sees_every_balance(site):
    owner, north = site
    give(owner, 500)
    page = owner.get("/platform/credits")
    assert page.status_code == 200 and "north" in page.text and "500" in page.text and "intact" in page.text
    assert north.get("/platform/credits").status_code == 403
    assert "UPI" in owner.get("/platform/users/2/credits").text
