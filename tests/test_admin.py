"""Home, admin panel, password requests, the cleaner case page and page speed. Synthetic data only."""
import re

from fastapi.testclient import TestClient

from app.cli import create_user
from app.main import create_app
from test_app import PASSWORD, consent, count, csrf, database, make_case  # noqa: F401
from test_flow import FakeClaude


def people(database, **kw):  # noqa: F811
    create_user(database, "boss", PASSWORD)          # the first account is the admin
    create_user(database, "ravi", PASSWORD)
    app = create_app(database, **kw)

    def sign_in(name, password=PASSWORD):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        c.status = c.post("/login", data={"username": name, "password": password},
                          follow_redirects=False).status_code
        return c

    return app, sign_in


def one(database, sql):  # noqa: F811
    with database.connect() as con:
        return con.execute(sql).fetchone()


def forgot(app, name):
    c = TestClient(app, base_url="https://testserver")
    return c.post("/forgot", data={"username": name})


def test_forgot_password_tells_nothing_about_who_exists(database):  # noqa: F811
    app, _ = people(database)
    real, unknown = forgot(app, "ravi"), forgot(app, "nobody")
    assert real.status_code == unknown.status_code == 200
    assert real.text == unknown.text and "your administrator has the request" in real.text
    forgot(app, "ravi")
    assert one(database, "SELECT COUNT(*) AS n FROM audit WHERE action = 'password.reset_requested'")["n"] == 1


def test_the_admin_sees_the_request_and_a_reset_clears_it(database):  # noqa: F811
    app, sign_in = people(database)
    forgot(app, "ravi")
    boss = sign_in("boss")
    assert "Password requests" in boss.get("/admin").text
    assert 'href="/users?q=ravi"' in boss.get("/admin").text
    boss.post("/users/ravi/password", data={"csrf": csrf(boss), "password": "another-synthetic-pass"})
    assert 'href="/users?q=ravi"' not in boss.get("/admin").text
    assert sign_in("ravi", "another-synthetic-pass").status == 303


def test_admin_pages_are_for_admins(database):  # noqa: F811
    _, sign_in = people(database)
    ravi = sign_in("ravi")
    assert ravi.get("/admin").status_code == 403
    assert ravi.post("/admin/cloud", data={"csrf": csrf(ravi), "enabled": "no"}).status_code == 403
    assert ravi.post("/users/boss/unlock", data={"csrf": csrf(ravi)}).status_code == 403
    assert "Admin panel" not in ravi.get("/").text


def test_a_locked_account_can_be_unlocked(database):  # noqa: F811
    _, sign_in = people(database)
    for _i in range(5):
        sign_in("ravi", "wrong-password-here")
    assert sign_in("ravi").status == 401
    boss = sign_in("boss")
    assert "Locked" in boss.get("/users").text
    boss.post("/users/ravi/unlock", data={"csrf": csrf(boss)})
    assert sign_in("ravi").status == 303


def test_users_can_be_searched(database):  # noqa: F811
    _, sign_in = people(database)
    page = sign_in("boss").get("/users?q=rav").text
    assert "/users/ravi/password" in page and "<b>boss</b>" not in page
    assert "/users/ravi/password" not in sign_in("boss").get("/users?q=zzz").text


def test_home_and_the_case_list_are_separate_pages(database):  # noqa: F811
    _, sign_in = people(database)
    boss = sign_in("boss")
    make_case(boss)
    home = boss.get("/").text
    assert "Continue working" in home and "SC-TEST-001" in home
    assert "SC-TEST-001" in boss.get("/cases?q=test-001").text
    assert "SC-TEST-001" not in boss.get("/cases?q=nothing").text


def test_case_page_does_not_name_the_cloud_model(database):  # noqa: F811
    _, sign_in = people(database, claude=FakeClaude())
    boss = sign_in("boss")
    url = make_case(boss).headers["location"]
    assert "Claude" not in boss.get(url).text and 'name="cloud"' in boss.get(url).text
    consent(boss, url)
    assert "Claude" not in boss.get(url).text
    assert count(boss, "cloud_consents") == 0        # not ticked, so not allowed


def test_the_cloud_tick_at_consent_records_it(database):  # noqa: F811
    _, sign_in = people(database, claude=FakeClaude())
    boss = sign_in("boss")
    url = make_case(boss).headers["location"]
    boss.post(url + "/consent", files={"form_file": ("c.pdf", b"%PDF-1.4 x", "application/pdf")},
              data={"csrf": csrf(boss), "legal_basis": "Written consent", "witness": "W", "cloud": "yes",
                    "confirm": ["present", "explained", "informed", "signed"]})
    assert count(boss, "cloud_consents") == 1


def test_the_admin_switch_stops_cloud_analysis_but_keeps_the_record(database):  # noqa: F811
    _, sign_in = people(database, claude=FakeClaude())
    boss = sign_in("boss")
    url = make_case(boss).headers["location"]
    consent(boss, url)
    boss.post(url + "/cloud", data={"csrf": csrf(boss), "confirm": "yes"})
    boss.post("/admin/cloud", data={"csrf": csrf(boss), "enabled": "no"})
    refused = boss.post(url + "/ai", data={"csrf": csrf(boss), "question": "who?", "engine": "claude"})
    assert refused.status_code == 409
    assert "switched off" in boss.get(url + "/ai").text
    assert "to Anthropic for analysis was allowed" in boss.get(url + "/report").text
    boss.post("/admin/cloud", data={"csrf": csrf(boss), "enabled": "yes"})
    assert "switched off" not in boss.get(url + "/ai").text


def test_static_files_are_kept_by_the_browser_and_pages_are_not(database):  # noqa: F811
    app, _ = people(database)
    c = TestClient(app, base_url="https://testserver")
    page = c.get("/login")
    assert page.headers["cache-control"] == "no-store"
    style = re.search(r'href="(/static/style\.css\?v=\w+)"', page.text)[1]
    for path in (style, "/static/fonts/inter-400.woff2"):
        assert "max-age=31536000" in c.get(path).headers["cache-control"]
    assert c.get(style).headers["content-encoding"] == "gzip"
