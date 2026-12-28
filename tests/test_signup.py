"""Self sign-up with phone verification by the service owner. Synthetic data only."""
import re

import pytest
from fastapi.testclient import TestClient

from app.cli import create_user, set_owner_email
from app.main import create_app
from test_app import PASSWORD, count, csrf, database  # noqa: F401

SECRET = "applicant-synthetic-pass"
FORM = {"first_name": "Sample", "last_name": "Applicant", "designation": "Inspector",
        "department": "Sample Cyber Police Station", "state": "Telangana", "district": "Hyderabad",
        "phone": "+91 90000 00001", "email": "Sample.Applicant@department.example", "password": SECRET,
        "repeat": SECRET, "agree": "yes"}
EMAIL = "sample.applicant@department.example"
CHECKS = ["answered", "confirmed", "email", "office"]


@pytest.fixture
def site(database):  # noqa: F811
    create_user(database, "owner", PASSWORD)
    app = create_app(database)

    def browser(name=None, password=PASSWORD):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        if name:
            c.reply = c.post("/login", data={"username": name, "password": password}, follow_redirects=False)
        return c

    browser.database = database
    return browser


def register(site, **over):
    return site().post("/register", data=FORM | over)


def decide(owner, action="activate", checks=CHECKS, signup=1, **over):
    data = {"csrf": csrf(owner), "action": action, "checks": checks, "agency": "new", "role": "admin",
            "notes": "Spoke on the published number", "reason": ""} | over
    return owner.post(f"/platform/signups/{signup}", data=data, follow_redirects=False)


def test_signing_up_waits_and_reaches_the_owner(site):
    page = register(site)
    assert page.status_code == 200 and "Wait for verification" in page.text and "0001" in page.text
    owner = site("owner")
    listed = owner.get("/platform/signups").text
    for word in ("Sample Applicant", "Inspector", "Sample Cyber Police Station", "Telangana", "Hyderabad",
                 "+91 90000 00001", EMAIL):
        assert word in listed, word
    assert re.search(r'Verification<b class="badge">1</b>', listed)
    with site.database.connect() as con:
        assert SECRET not in str(dict(con.execute("SELECT * FROM registrations").fetchone()))


@pytest.mark.parametrize("change", [{"first_name": ""}, {"district": ""}, {"state": "Nowhere"}, {"phone": "12345"},
                                    {"email": "not-an-email"}, {"email": "a/b@department.example"},
                                    {"password": "short", "repeat": "short"}, {"repeat": "different-pass-here"},
                                    {"agree": ""}])
def test_a_bad_form_is_refused(site, change):
    page = register(site, **change)
    assert page.status_code == 400
    assert count(site(), "registrations") == 0


def test_the_same_email_is_kept_once_and_the_answer_looks_the_same(site):
    register(site)
    again = register(site, first_name="Other")
    assert again.status_code == 200 and "Wait for verification" in again.text
    assert count(site(), "registrations") == 1


def test_an_applicant_cannot_get_in_before_activation(site):
    register(site)
    waiting = site(EMAIL, SECRET)
    assert waiting.reply.status_code == 200 and "Wait for verification" in waiting.reply.text
    assert waiting.get("/cases", follow_redirects=False).headers["location"] == "/login"
    assert site(EMAIL, "wrong-synthetic-pass").reply.status_code == 401
    for _ in range(5):
        site(EMAIL, "wrong-synthetic-pass")
    assert site(EMAIL, SECRET).reply.status_code == 401   # locked, like an account


def test_activation_needs_all_four_checks_then_the_email_signs_in(site):
    register(site)
    owner = site("owner")
    assert decide(owner, checks=CHECKS[:3]).status_code == 400
    assert count(owner, "users") == 1
    assert decide(owner).status_code == 303
    person = site("Sample.Applicant@department.example", SECRET)
    assert person.reply.status_code == 303
    assert person.get("/cases").status_code == 200
    with site.database.connect() as con:
        user = con.execute("SELECT u.*, o.name FROM users u JOIN organisations o ON o.id = u.org_id "
                           "WHERE username = ?", (EMAIL,)).fetchone()
        kept = con.execute("SELECT * FROM registrations").fetchone()
    assert (user["role"], user["full_name"], user["name"], user["platform"]) == (
        "admin", "Sample Applicant", "Sample Cyber Police Station", 0)
    assert kept["status"] == "activated" and kept["pw_hash"] == "" and kept["decided_by"] == "owner"
    log = owner.get("/audit").text
    assert "signup.received" in log and "signup.activated" in log
    assert decide(owner).status_code == 409   # already decided


def test_joining_an_existing_agency(site):
    register(site)
    owner = site("owner")
    assert decide(owner, agency="1", role="examiner").status_code == 303
    with site.database.connect() as con:
        user = con.execute("SELECT * FROM users WHERE username = ?", (EMAIL,)).fetchone()
    assert (user["org_id"], user["role"]) == (1, "examiner")
    assert count(owner, "organisations") == 1


def test_not_answered_stays_waiting_and_rejection_needs_a_reason(site):
    register(site)
    owner = site("owner")
    assert decide(owner, "not_answered", checks=[]).status_code == 303
    assert "Sample Applicant" in owner.get("/platform/signups?show=not_answered").text
    assert decide(owner, "reject", checks=[]).status_code == 400
    assert decide(owner, "reject", checks=[], reason="Not an officer").status_code == 303
    assert site(EMAIL, SECRET).reply.status_code == 401
    assert register(site).status_code == 200 and count(owner, "registrations") == 2


def test_only_the_service_owner_sees_sign_ups(site):
    register(site)
    owner = site("owner")
    decide(owner)
    admin = site(EMAIL, SECRET)   # admin of the new agency
    assert admin.get("/platform/signups").status_code == 403
    assert admin.get("/platform/signups/1").status_code == 403
    assert "/platform/signups" not in admin.get("/").text


def test_the_owner_signs_in_with_their_email(site):
    assert set_owner_email(site.database, "Admin@Company.example")
    assert site("admin@company.example").reply.status_code == 303
    assert site("owner").reply.status_code == 303
    register(site, email="admin@company.example")   # nobody else can claim it
    assert count(site(), "registrations") == 0
    owner = site("owner")
    owner.post("/users", data={"csrf": csrf(owner), "username": "admin@company.example", "full_name": "",
                               "role": "examiner", "password": SECRET})
    assert count(owner, "users") == 1


def test_sign_up_is_offered_on_the_public_pages(site):
    assert 'href="/register"' in site().get("/login").text
    assert 'href="/register"' in site().get("/demo").text
