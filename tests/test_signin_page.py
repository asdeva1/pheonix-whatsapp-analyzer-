"""The public landing page, the sign-in page and staying signed in. Synthetic data only."""
import time

from app import security
from test_app import PASSWORD, client, database, login  # noqa: F401
from test_website import visitor

DAY = 86400


def sign_in(c, **extra):
    return c.post("/login", data={"username": "examiner", "password": PASSWORD} | extra, follow_redirects=False)


def age_session(client, seconds):  # noqa: F811
    with client.database.connect() as con:
        con.execute("UPDATE sessions SET last_seen = last_seen - ?, "
                    "remember_until = CASE WHEN remember_until > 0 THEN remember_until - ? ELSE 0 END",
                    (seconds, seconds))


def opens(c):
    return c.get("/cases", follow_redirects=False).status_code == 200


def test_without_remember_the_cookie_ends_with_the_browser_and_idle_time(client):  # noqa: F811
    reply = sign_in(client)
    assert "max-age" not in reply.headers["set-cookie"].lower()
    age_session(client, security.IDLE_SECONDS + 1)
    assert not opens(client)


def test_remember_keeps_a_person_signed_in_for_30_days_and_no_longer(client):  # noqa: F811
    cookie = sign_in(client, remember="yes").headers["set-cookie"].lower()
    assert f"max-age={30 * DAY}" in cookie and "httponly" in cookie and "secure" in cookie
    age_session(client, 29 * DAY)
    assert opens(client)
    age_session(client, 2 * DAY)
    assert not opens(client)


def test_the_sign_in_page_matches_the_approved_design(client):  # noqa: F811
    page = visitor(client).get("/login").text
    for wanted in ('name="username"', 'type="password"', 'name="remember"', "Forgot password",
                   'href="/register"', "data-recent", "data-reveal", "Create new account"):
        assert wanted in page, wanted
    for unwanted in ("google", "facebook", "twitter", "you agree", "video"):
        assert unwanted not in page.lower(), unwanted


def test_a_signed_in_page_names_the_person_for_the_recent_list(client):  # noqa: F811
    login(client)
    assert 'data-me="examiner"' in client.get("/").text


def test_the_landing_page_has_the_approved_sections_and_obeys_the_content_policy(client):  # noqa: F811
    c = visitor(client)
    for path in ("/", "/login"):
        page = c.get(path).text
        assert "style=" not in page and "<style" not in page and "<script>" not in page, path
    home = c.get("/").text
    for wanted in ('id="how"', 'id="features"', 'id="evidence"', 'id="demo"', "made-up data", "source message"):
        assert wanted in home, wanted
    assert "SmartPass" not in home and "AI Forensics" not in home


def test_an_old_database_gains_the_new_column(client):  # noqa: F811
    with client.database.connect() as con:
        con.execute("ALTER TABLE sessions DROP COLUMN remember_until")
    client.database.init()
    assert sign_in(client, remember="yes").status_code == 303 and opens(client)
