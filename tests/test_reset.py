"""Forgot password: the service owner calls, then makes a one-time link. Synthetic data only."""
import re
import time

import pytest
from fastapi.testclient import TestClient

from app.cli import create_user
from app.main import create_app
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_signup import EMAIL, FORM, SECRET, decide, register, site  # noqa: F401

PHONE = "+91 90000 00001"
FRESH = "brand-new-synthetic-pass"
CHECKS = ["answered", "confirmed", "asked"]


@pytest.fixture
def waiting(site):
    register(site)
    decide(site("owner"), role="examiner")
    return site


def forgot(site, username=EMAIL, phone=PHONE):
    return site().post("/forgot", data={"username": username, "phone": phone})


def asked(site) -> str:
    with site.database.connect() as con:
        return con.execute("SELECT reset_requested FROM users WHERE username = ?", (EMAIL,)).fetchone()["reset_requested"]


def user_id(site):
    with site.database.connect() as con:
        return con.execute("SELECT id FROM users WHERE username = ?", (EMAIL,)).fetchone()["id"]


def make_link(owner, uid, checks=CHECKS, action="link"):
    return owner.post(f"/platform/resets/{uid}", data={"csrf": csrf(owner), "action": action, "checks": checks},
                      follow_redirects=False)


def token(page):
    return re.search(r"/reset#([A-Za-z0-9_-]+)", page.text)[1]


def use(site, secret, password=FRESH, repeat=None):
    c = site()
    return c, c.post("/reset", data={"token": secret, "password": password, "repeat": repeat or password},
                     follow_redirects=False)


def test_the_request_needs_the_registered_number_and_answers_the_same(waiting):
    wrong, unknown = forgot(waiting, phone="9111111111"), forgot(waiting, username="nobody@x.example")
    assert asked(waiting) == ""
    right = forgot(waiting, phone="90000 00001")
    assert asked(waiting) and "Request received" in right.text
    assert wrong.text == unknown.text == right.text


def test_only_the_owner_sees_the_requests_with_the_registered_number(waiting):
    forgot(waiting)
    owner = waiting("owner")
    listed = owner.get("/platform/resets").text
    assert EMAIL in listed and PHONE in listed
    assert re.search(r'Password resets<b class="badge">1</b>', listed)
    user = waiting(EMAIL, SECRET)
    assert user.get("/platform/resets").status_code == 403


def test_a_link_needs_every_check_and_works_once(waiting):
    forgot(waiting)
    owner, uid = waiting("owner"), user_id(waiting)
    assert make_link(owner, uid, checks=CHECKS[:2]).status_code == 400
    signed_in = waiting(EMAIL, SECRET)
    forgot(waiting)                                   # signing in closed the first request
    page = make_link(owner, uid)
    assert page.status_code == 200
    secret = token(page)
    with waiting.database.connect() as con:
        assert secret not in str(dict(con.execute("SELECT * FROM reset_links").fetchone()))
    _, bad = use(waiting, secret, repeat="something-else-entirely")
    assert bad.status_code == 400
    fresh, done = use(waiting, secret)
    assert done.status_code == 303 and fresh.get("/", follow_redirects=False).status_code == 200
    assert waiting(EMAIL, FRESH).reply.status_code == 303
    assert signed_in.get("/cases", follow_redirects=False).status_code == 303   # old sessions ended
    assert use(waiting, secret)[1].status_code == 400
    assert asked(waiting) == ""


def test_a_link_ends_after_thirty_minutes(waiting, monkeypatch):
    forgot(waiting)
    secret = token(make_link(waiting("owner"), user_id(waiting)))
    later = time.time() + 31 * 60
    monkeypatch.setattr(time, "time", lambda: later)
    assert use(waiting, secret)[1].status_code == 400


def test_a_link_cannot_be_made_without_a_request(waiting):
    owner = waiting("owner")
    assert make_link(owner, user_id(waiting)).status_code == 409


def test_rejecting_or_not_answered(waiting):
    forgot(waiting)
    owner, uid = waiting("owner"), user_id(waiting)
    make_link(owner, uid, checks=[], action="not_answered")
    assert "Not answered" in owner.get("/platform/resets").text and asked(waiting)
    make_link(owner, uid, checks=[], action="reject")
    assert asked(waiting) == "" and count(waiting(), "reset_links") == 0


def test_an_account_without_a_number_is_marked_as_such(site):
    create_user(site.database, "staff", PASSWORD)
    forgot(site, username="staff", phone="9222222222")
    listed = site("owner").get("/platform/resets").text
    assert "No verified number" in listed and "92222" not in listed


def test_the_reset_and_sign_in_pages_show_their_error_once(database):  # noqa: F811
    from fastapi.testclient import TestClient
    from app.main import create_app
    c = TestClient(create_app(database), base_url="https://testserver")
    ended = c.post("/reset", data={"token": "gone", "password": "x" * 20, "repeat": "x" * 20})
    assert ended.status_code == 400 and ended.text.count("This link has ended") == 1
    wrong = c.post("/login", data={"username": "nobody", "password": "wrong-password-here"})
    assert wrong.status_code == 401 and wrong.text.count('role="alert"') == 1
