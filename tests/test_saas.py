"""Several agencies on one server. None may see anything of another. Synthetic data only."""
import pytest
from fastapi.testclient import TestClient

from app.cli import create_user
from app.main import create_app
from test_ai import FakeModel, ask
from test_app import PASSWORD, consent, count, csrf, database, make_case, person  # noqa: F401
from test_chats import upload

TEMP = "temporary-synthetic-pass"
NEW = "chosen-synthetic-pass"


@pytest.fixture
def site(database):  # noqa: F811
    create_user(database, "owner", PASSWORD)          # the first account runs the service
    app = create_app(database, llm=FakeModel(), launch=lambda job: job())

    def browser(name, password=PASSWORD):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        c.status = c.post("/login", data={"username": name, "password": password},
                          follow_redirects=False).status_code
        return c

    owner = browser("owner")

    def agency(name, admin):
        made = owner.post("/platform", data={"csrf": csrf(owner), "name": name, "username": admin,
                                             "full_name": "", "password": TEMP}, follow_redirects=False)
        assert made.status_code == 303, made.text
        with database.connect() as con:          # agencies pay for cases; give this one something to spend
            who = con.execute("SELECT id FROM users WHERE username = ?", (admin,)).fetchone()["id"]
        owner.post(f"/platform/users/{who}/transfer",
                   data={"csrf": csrf(owner), "rupees": 1000, "reference": f"test {who}"})
        c = browser(admin, TEMP)
        c.post("/account/password", data={"csrf": csrf(c), "current": TEMP, "password": NEW, "repeat": NEW})
        return c

    browser.owner, browser.agency, browser.owner_client = owner, agency, owner
    return browser


def case_with_evidence(c, ref):
    url = make_case(c, case_ref=ref).headers["location"]
    consent(c, url)
    upload(c, url)
    run = ask(c, url).headers["location"]
    return url, run


def two(site):
    north, south = site.agency("North Police", "north"), site.agency("South Police", "south")
    return north, south, case_with_evidence(north, "FIR-001"), case_with_evidence(south, "FIR-002")


def test_another_agency_cannot_open_anything_of_a_case(site):
    north, south, (url, run), _ = two(site)
    export = north.post(url + "/chat/1/export", follow_redirects=False,
                        data={"csrf": csrf(north), "readable": "yes"}).headers["location"]
    for stranger in (south, site.owner):              # not even the company that runs the service
        for path in (url, run, url + "/messages", url + "/report", url + "/link", url + "/chat/1",
                     url + "/review", url + "/ai/progress", export, export + "/download",
                     export + "/certificate"):
            assert stranger.get(path, follow_redirects=False).status_code == 404, path
        token = csrf(stranger)
        for path, data in ((url + "/ai", {"question": "x"}), (url + "/chat/1/export", {"readable": "yes"}),
                           (url + "/ai/findings/1", {"verdict": "confirmed"}),
                           (url + "/members", {"username": "south"}), (url + "/cloud", {"withdraw": "1"})):
            assert stranger.post(path, data={"csrf": token} | data).status_code == 404, path
    assert north.get(export).status_code == 200


def test_lists_show_only_your_own_agency(site):
    north, south, *_ = two(site)
    assert "FIR-001" in north.get("/cases").text and "FIR-002" not in north.get("/cases").text
    assert "FIR-002" not in north.get("/").text
    assert "FIR-001" not in site.owner.get("/cases").text
    users = north.get("/users").text
    assert "<b>north</b>" in users and "<b>south</b>" not in users and "<b>owner</b>" not in users
    assert "south" not in north.get("/admin").text
    log = north.get("/audit").text
    assert "FIR-001" in log and "FIR-002" not in log and "<td>south</td>" not in log


def test_an_admin_cannot_touch_another_agencys_users(site):
    north, south, (url, _), _ = two(site)
    for path, data in (("/users/south/password", {"password": TEMP}), ("/users/south/active", {"active": "no"}),
                       ("/users/south/unlock", {}), ("/users/owner/password", {"password": TEMP})):
        assert north.post(path, data={"csrf": csrf(north)} | data).status_code == 404, path
    assert north.post(url + "/members", data={"csrf": csrf(north), "username": "south"}).status_code == 404


def test_a_new_user_joins_the_admins_agency(site):
    north, south = site.agency("North Police", "north"), site.agency("South Police", "south")
    north.post("/users", data={"csrf": csrf(north), "password": TEMP} | person("constable"))
    assert "constable@department.example" in north.get("/users").text
    assert "constable@department.example" not in south.get("/users").text


def test_two_agencies_may_use_the_same_case_number(site):
    north, south = site.agency("North Police", "north"), site.agency("South Police", "south")
    assert make_case(north, case_ref="FIR-7").status_code == 303
    assert make_case(south, case_ref="FIR-7").status_code == 303
    assert make_case(south, case_ref="FIR-7").status_code == 400


def test_only_the_service_owner_manages_agencies_and_the_cloud_switch(site):
    north = site.agency("North Police", "north")
    assert north.get("/platform").status_code == 403
    assert north.post("/platform/2/active", data={"csrf": csrf(north), "active": "no"}).status_code == 403
    assert north.post("/admin/cloud", data={"csrf": csrf(north), "enabled": "no"}).status_code == 403
    assert "North Police" in site.owner.get("/platform").text


def test_a_suspended_agency_is_signed_out_and_cannot_sign_in(site):
    north = site.agency("North Police", "north")
    site.owner.post("/platform/2/active", data={"csrf": csrf(site.owner), "active": "no"})
    assert north.get("/", follow_redirects=False).headers["location"] == "/login"
    assert site("north", NEW).status == 401
    site.owner.post("/platform/2/active", data={"csrf": csrf(site.owner), "active": "yes"})
    assert site("north", NEW).status == 303
    assert site.owner.post("/platform/1/active", data={"csrf": csrf(site.owner), "active": "no"}).status_code == 400


def test_the_same_agency_or_username_is_not_made_twice(site):
    site.agency("North Police", "north")
    for name, admin in (("north police", "second"), ("Other", "north"), ("", "third")):
        reply = site.owner.post("/platform", data={"csrf": csrf(site.owner), "name": name, "username": admin,
                                                   "password": TEMP}, follow_redirects=False)
        assert reply.status_code == 400, (name, admin)
    assert count(site.owner, "organisations") == 2
