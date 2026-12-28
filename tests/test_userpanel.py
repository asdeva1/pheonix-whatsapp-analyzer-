"""The signed-in screens: dashboard tiles, case lists, estimate, credits, account. Synthetic data only."""
import re

from app import audit, credits
from test_app import PASSWORD, consent, count, csrf, database, make_case  # noqa: F401
from test_chats import upload
from test_credits import NEW, Claude, balance, cloud, give, ready, site  # noqa: F401


def analyse(c, url, **over):
    data = {"csrf": csrf(c), "question": "What was shared?", "engine": "core", "mode": "full"} | over
    return c.post(url + "/ai", data=data, follow_redirects=False)


def run(c, url, **over):
    return analyse(c, url, confirm="yes", **over)


def tiles(page):
    return dict(re.findall(r'<a href="([^"]+)" class="tile [^"]*">.*?<span class="tl">([^<]+)</span>', page, re.S))


def test_dashboard_tiles_open_what_is_behind_them(site):
    owner, north = site
    give(owner, 1000)
    ready(north)
    links = tiles(north.get("/").text)
    assert links["/cases"] == "Cases opened"
    assert links["/cases?show=analysed"] == "Cases analysed"
    assert links["/analyses"] == "Analyses this month"
    assert "Credit balance" in north.get("/").text and 'href="/credits"' in north.get("/").text
    assert "Recent cases" in north.get("/").text and "FIR-001" in north.get("/").text


def test_the_agency_that_is_not_charged_sees_no_credit_tiles(site):
    owner, _ = site
    home = owner.get("/").text
    assert "Cases opened" in home and "Credit balance" not in home and "Credits used" not in home


def test_analysed_cases_and_analyses_are_listed(site):
    owner, north = site
    give(owner, 2000)
    asked = ready(north, "FIR-001")
    ready(north, "FIR-002")
    run(north, asked)
    analysed = north.get("/cases?show=analysed").text
    assert "FIR-001" in analysed and "FIR-002" not in analysed
    mine = north.get("/analyses").text
    assert "What was shared?" in mine and "FIR-001" in mine
    assert "What was shared?" not in owner.get("/analyses").text


def test_case_lists_show_no_credit_figures(site):
    owner, north = site
    give(owner, 1000)
    ready(north)
    for path in ("/", "/cases"):
        table = re.search(r"<table.*?</table>", north.get(path).text, re.S)[0]
        assert "credit" not in table.lower(), path


def test_only_the_service_owner_sees_the_admin_menu(site):
    owner, north = site
    menu = lambda c: re.search(r"<nav.*?</nav>", c.get("/").text, re.S)[0]
    pages = ('href="/admin"', 'href="/users"', 'href="/audit"', 'href="/platform"', 'href="/platform/resets"')
    for link in pages:
        assert link not in menu(north), link
        assert link in menu(owner), link


def test_asking_shows_the_estimated_credits_before_anything_runs(site, cloud):
    owner, north = site
    give(owner, 300)
    url = ready(north)               # 200 spent on the case
    ask = north.get(url + "/ai").text
    assert "Ask · see estimate" in ask and "for each 5,000" not in ask
    before = balance(north)
    page = analyse(north, url).text
    assert "Estimated credits" in page and f'<div class="big">{credits.FULL}</div>' in page
    assert "Quick question" in page and "Full analysis" in page
    assert f"<b>{before:,}</b>" in page and f"<b>{before - credits.FULL:,}</b>" in page
    assert f"Run analysis · {credits.FULL} credits" in page
    assert count(north, "ai_runs") == 0 and balance(north) == before and not cloud.prompts


def test_a_low_balance_offers_credits_instead_of_running(site):
    owner, north = site
    give(owner, credits.CASE + 25)
    url = ready(north)
    page = analyse(north, url).text
    assert "Add credits" in page and "Run analysis" not in page and "at least 15" in page


def test_an_account_that_is_not_charged_still_sees_the_estimate(site):
    owner, _ = site
    url = ready(owner)
    page = analyse(owner, url).text
    assert "Estimated credits" in page and "not charged" in page and "Run analysis" in page


def test_any_user_can_ask_for_credits_including_their_own_amount(site):
    owner, north = site
    north.post("/users", data={"csrf": csrf(north), "password": "temporary-synthetic-pass", "role": "examiner",
                               "first_name": "Sample", "last_name": "Officer", "designation": "SI",
                               "department": "North Police", "state": "Telangana", "district": "Hyderabad",
                               "phone": "9000000002", "email": "si@department.example"})
    from fastapi.testclient import TestClient
    si = TestClient(north.app, base_url="https://testserver")
    si.database = north.database
    si.post("/login", data={"username": "si@department.example", "password": "temporary-synthetic-pass"})
    si.post("/account/password", data={"csrf": csrf(si), "current": "temporary-synthetic-pass",
                                       "password": NEW, "repeat": NEW})
    assert "Request top-up" in si.get("/credits").text
    r = si.post("/credits/request", data={"csrf": csrf(si), "amount": "499"}, follow_redirects=False)
    assert r.status_code == 400 and count(si, "topup_requests") == 0
    si.post("/credits/request", data={"csrf": csrf(si), "amount": "750", "pack": "1"})
    with si.database.connect() as con:
        row = con.execute("SELECT rupees, credits FROM topup_requests").fetchone()
    assert (row["rupees"], row["credits"]) == (750, 750)


def test_history_shows_what_was_paid(site):
    owner, north = site
    north.post("/credits/request", data={"csrf": csrf(north), "pack": "1"})
    owner.post("/platform/requests/1", data={"csrf": csrf(owner)})
    page = north.get("/credits").text
    assert "Paid" in page and "₹2,000" in page and "+2,200" in page and "Bought this year" in page


def test_monthly_use_is_drawn_without_inline_styles(site):
    owner, north = site
    give(owner, 1000)
    ready(north)
    home = north.get("/").text
    assert "Credits used by month" in home and "<rect" in home and " style=" not in home


def test_account_shows_the_details_that_were_given(site):
    owner, north = site
    north.post("/users", data={"csrf": csrf(north), "password": "temporary-synthetic-pass", "role": "examiner",
                               "first_name": "Sample", "last_name": "Officer", "designation": "Sub Inspector",
                               "department": "North Police", "state": "Telangana", "district": "Hyderabad",
                               "phone": "9000000002", "email": "si@department.example"})
    from fastapi.testclient import TestClient
    si = TestClient(north.app, base_url="https://testserver")
    si.database = north.database
    si.post("/login", data={"username": "si@department.example", "password": "temporary-synthetic-pass"})
    si.post("/account/password", data={"csrf": csrf(si), "current": "temporary-synthetic-pass",
                                       "password": NEW, "repeat": NEW})
    page = si.get("/account").text
    for word in ("Sub Inspector", "Hyderabad", "+91 90000 00002", "si@department.example", "Change password"):
        assert word in page, word
    assert 'action="/account/name"' not in page
    assert si.post("/account/name", data={"csrf": csrf(si), "full_name": "Someone Else"}).status_code == 403


def test_the_ask_page_starts_on_the_engine_that_shows_an_estimate(site, cloud):
    owner, north = site
    give(owner, 300)
    page = north.get(ready(north) + "/ai").text
    assert re.search(r'name="engine" value="core" checked', page)
    assert not re.search(r'name="engine" value="local" checked', page)
