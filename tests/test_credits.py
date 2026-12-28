"""Prepaid credits for agencies other than the one that runs the service. Synthetic data only."""
from itertools import count as counter

import pytest
from fastapi.testclient import TestClient

from app import audit, credits
from app.cli import create_user
from app.llm import LLMError
from app.main import create_app
from test_ai import FakeModel, ask
from test_app import PASSWORD, consent, count, csrf, database, make_case  # noqa: F401
from test_chats import upload

_refs = counter(1)
TEMP, NEW = "temporary-synthetic-pass", "chosen-synthetic-pass"


class Claude(FakeModel):
    name = "claude-haiku-5-5"


@pytest.fixture
def cloud():
    return Claude()


@pytest.fixture
def site(database, cloud):  # noqa: F811
    create_user(database, "owner", PASSWORD)
    app = create_app(database, llm=FakeModel(), claude=cloud, launch=lambda job: job())

    def browser(name, password):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        c.post("/login", data={"username": name, "password": password})
        return c

    owner = browser("owner", PASSWORD)
    owner.post("/platform", data={"csrf": csrf(owner), "name": "North Police", "username": "north",
                                  "full_name": "", "password": TEMP})
    north = browser("north", TEMP)
    north.post("/account/password", data={"csrf": csrf(north), "current": TEMP, "password": NEW, "repeat": NEW})
    owner.database = database
    return owner, north


def give(owner, amount, user=2):
    """Adds this many credits, as a bank transfer of the rupees they cost."""
    return owner.post(f"/platform/users/{user}/transfer", follow_redirects=False,
                      data={"csrf": csrf(owner), "rupees": int(amount) // credits.RATE, "reference": f"UPI {next(_refs)}"})


def balance(c, user=2):
    with c.database.connect() as con:
        return credits.balance(con, user)


def ready(c, ref="FIR-001"):
    url = make_case(c, case_ref=ref).headers["location"]
    consent(c, url)
    upload(c, url)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    return url


def analyse(c, url, **over):
    return ask(c, url, engine="claude", confirm="yes", **over)


def test_opening_a_case_costs_nothing(site):
    owner, north = site
    assert make_case(north, case_ref="FIR-001").status_code == 303
    assert balance(north) == 0 and count(north, "credit_ledger") == 0
    assert "credits" not in north.get("/cases/new").text.split("<form")[1]


def test_the_agency_that_runs_the_service_is_not_charged(site):
    owner, _ = site
    assert make_case(owner, case_ref="OWN-001").status_code == 303
    assert count(owner, "credit_ledger") == 0


def test_analyses_cost_credits_and_the_cost_is_shown_first(site, cloud):
    owner, north = site
    give(owner, 500)
    url = ready(north)
    seen = ask(north, url, engine="claude", mode="full")
    assert "40 credits" in seen.text and balance(north) == 500
    assert analyse(north, url, mode="full").status_code == 303
    assert balance(north) == 460
    analyse(north, url, mode="quick", terms='["quotation"]')
    assert balance(north) == 450


def test_too_few_credits_sends_nothing(site, cloud):
    owner, north = site
    give(owner, 5)
    url = ready(north)
    refused = analyse(north, url)
    assert refused.status_code == 400 and "credits" in refused.text
    assert cloud.prompts == [] and count(north, "ai_runs") == 0 and balance(north) == 5


def test_an_analysis_that_read_nothing_gives_the_credits_back(site, cloud):
    owner, north = site
    give(owner, 500)
    url = ready(north)
    cloud.replies = [LLMError("The AI did not answer.")]
    analyse(north, url)
    assert balance(north) == 500
    assert balance(north) == 500, "returned once only"


def test_monthly_credits_are_used_first_and_do_not_pile_up(site, monkeypatch):
    owner, north = site
    owner.post("/platform/users/2/plan", data={"csrf": csrf(owner), "plan": "team"})
    give(owner, 100)
    assert balance(north) == 3100
    analyse(north, ready(north), mode="full")
    assert balance(north) == 3060
    real = audit.now
    monkeypatch.setattr(audit, "now", lambda: "2999-01" + real()[7:])
    assert balance(north) == 3100, "a new month: 3,000 again, bought credits kept"


def test_only_the_owner_adds_credits_and_an_admin_can_ask(site):
    owner, north = site
    assert give(north, 500).status_code == 403
    north.post("/credits/request", data={"csrf": csrf(north), "pack": "1"})
    assert "2,500" in owner.get("/platform/credits").text
    owner.post("/platform/requests/1", data={"csrf": csrf(owner)})
    assert balance(north) == 2500
    assert owner.post("/platform/requests/1", data={"csrf": csrf(owner)}).status_code == 404
    page = north.get("/credits").text
    assert "2,500" in page and "Top-up" in page


def test_a_quick_question_reads_at_most_a_thousand_messages_for_ten_credits(site):
    owner, north = site
    give(owner, 500)
    url = ready(north)
    analyse(north, url, mode="quick", terms='["quotation"]', limit="0")
    with north.database.connect() as con:
        assert con.execute("SELECT max_messages FROM ai_runs").fetchone()["max_messages"] == 1000
    assert balance(north) == 490


def test_the_dearer_model_is_not_offered_for_analysis_to_a_paying_agency(database, cloud):  # noqa: F811
    class Sonnet(Claude):
        name = "claude-sonnet-5-6"

    create_user(database, "owner", PASSWORD)
    app = create_app(database, llm=FakeModel(), claude=cloud, writer=Sonnet(), launch=lambda job: job())

    def browser(name, password):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        c.post("/login", data={"username": name, "password": password})
        return c

    owner = browser("owner", PASSWORD)
    owner.post("/platform", data={"csrf": csrf(owner), "name": "North Police", "username": "north",
                                  "full_name": "", "password": TEMP})
    north = browser("north", TEMP)
    north.post("/account/password", data={"csrf": csrf(north), "current": TEMP, "password": NEW, "repeat": NEW})
    owner.database = database
    give(owner, 500)
    url = ready(north)
    assert 'value="claude_deep"' not in north.get(url + "/ai").text


def test_credits_stay_spent_when_some_of_the_chats_were_read(site):
    owner, north = site
    give(owner, 500)
    url = ready(north)
    analyse(north, url)
    with north.database.connect() as con:
        con.execute("UPDATE ai_runs SET status = 'failed', done = 2, failed = 1")
    assert balance(north) == 460
    with north.database.connect() as con:
        con.execute("UPDATE ai_runs SET failed = 2")
    assert balance(north) == 500
