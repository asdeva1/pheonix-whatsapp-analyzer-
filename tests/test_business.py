"""The monthly limit, the analysis queue and the paid Sonnet report. Synthetic data only."""
import pytest
from fastapi.testclient import TestClient

from app.cli import create_user
from app.main import create_app
from test_ai import FakeModel, ask, loaded, queued
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_flow import FakeClaude
from test_writeup import Writer


def paid(database, monkeypatch, limit="2"):  # noqa: F811
    monkeypatch.setenv("PHOENIX_MONTHLY_LIMIT", limit)
    create_user(database, "examiner", PASSWORD)
    cloud, jobs = FakeClaude(), []
    app = create_app(database, claude=cloud, launch=jobs.append)
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    url = loaded(c)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    return c, url, cloud, jobs


def start(c, url):
    return ask(c, url, engine="claude", confirm="yes")


def statuses(database):  # noqa: F811
    with database.connect() as con:
        return [r["status"] for r in con.execute("SELECT status FROM ai_runs ORDER BY id").fetchall()]


def test_the_monthly_limit_counts_down_and_then_refuses(database, monkeypatch):  # noqa: F811
    c, url, _, jobs = paid(database, monkeypatch)
    assert "2 of 2 analyses left this month" in c.get(url + "/ai").text
    assert start(c, url).status_code == 303
    jobs[-1]()
    assert "1 of 2 analyses left this month" in c.get(url + "/ai").text
    assert start(c, url).status_code == 303
    jobs[-1]()
    refused = start(c, url)
    assert refused.status_code == 400 and "used all 2 analyses" in refused.text
    assert count(c, "ai_runs") == 2


def test_last_months_runs_and_cancelled_waits_do_not_count(database, monkeypatch):  # noqa: F811
    c, url, _, jobs = paid(database, monkeypatch)
    start(c, url)
    jobs[-1]()
    with database.connect() as con:
        con.execute("UPDATE ai_runs SET created_at = '2000-01-01T00:00:00Z'")
    start(c, url)   # this month, running
    start(c, url)   # waits
    c.post(url + "/ai/runs/3/stop", data={"csrf": csrf(c)})
    assert "1 of 2 analyses left this month" in c.get(url + "/ai").text


def test_a_second_question_waits_its_turn_and_then_runs(database):  # noqa: F811
    model = FakeModel()
    c, jobs = queued(database, model)
    url = loaded(c)
    assert ask(c, url).status_code == 303
    second = ask(c, url)
    assert second.status_code == 303 and statuses(database) == ["running", "queued"]
    assert len(jobs) == 1
    page = c.get(second.headers["location"]).text
    assert "Waiting in line" in page and "1 analysis ahead of you" in page
    reply = c.get(url + "/ai/progress?run=2").json()
    assert (reply["state"], reply["ahead"]) == ("queued", 1)
    assert c.get(url + "/ai/progress").json()["run"] == 1, "the strip follows the one being read"
    jobs[0]()
    assert statuses(database) == ["done", "done"]


def test_waiting_questions_continue_after_a_restart(database):  # noqa: F811
    model = FakeModel()
    c, _ = queued(database, model)
    url = loaded(c)
    ask(c, url)
    ask(c, url)
    later = []
    create_app(database, llm=model, launch=later.append)
    assert statuses(database) == ["interrupted", "running"]
    later[0]()
    assert statuses(database) == ["interrupted", "done"]


def test_one_broken_run_does_not_block_the_queue(database):  # noqa: F811
    model = FakeModel()
    c, jobs = queued(database, model)
    url = loaded(c)
    ask(c, url)
    ask(c, url)
    model.replies = [RuntimeError("boom"), {"findings": []}]
    jobs[0]()
    assert statuses(database) == ["failed", "done"]


def test_a_finding_can_be_set_back_to_not_checked(database):  # noqa: F811
    c, jobs = queued(database, FakeModel())
    url = loaded(c)
    ask(c, url)
    jobs[0]()
    with database.connect() as con:
        finding = con.execute("SELECT id FROM ai_findings").fetchone()["id"]
    for verdict, saved in (("confirmed", "confirmed"), ("undo", "")):
        c.post(f"{url}/ai/findings/{finding}", data={"csrf": csrf(c), "verdict": verdict})
        with database.connect() as con:
            assert con.execute("SELECT verdict FROM ai_findings").fetchone()["verdict"] == saved


class Named(Writer):
    def __init__(self, name):
        super().__init__()
        self.name = name


def reviewed(database):  # noqa: F811
    create_user(database, "examiner", PASSWORD, role="admin")
    cheap, dear = Named("claude-cheap"), Named("claude-dear")
    cheap.vision = dear.vision = False
    cheap.engine = dear.engine = "claude"
    c = TestClient(create_app(database, claude=cheap, writer=dear, launch=lambda job: job()),
                   base_url="https://testserver")
    c.database = database
    url = loaded(c)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    start(c, url)
    with database.connect() as con:
        finding = con.execute("SELECT id FROM ai_findings").fetchone()["id"]
    c.post(f"{url}/ai/findings/{finding}", data={"csrf": csrf(c), "verdict": "confirmed"})
    return c, url, cheap, dear


def test_the_report_uses_the_low_cost_model_unless_sonnet_is_chosen(database):  # noqa: F811
    c, url, cheap, dear = reviewed(database)
    page = c.get(url + "/report").text
    assert "Sonnet report" in page and "₹20" in page
    before = len(cheap.prompts)
    c.post(url + "/report", data={"csrf": csrf(c), "run": 1})
    assert len(cheap.prompts) == before + 1 and not dear.prompts
    c.post(url + "/report", data={"csrf": csrf(c), "run": 1, "level": "sonnet"})
    assert len(dear.prompts) == 1
    log = c.get("/audit").text
    assert "report.sonnet" in log and "₹20" in log
    usage = c.get("/users").text
    assert "1 analysis" in usage and "1 Sonnet report" in usage


def test_without_a_sonnet_key_there_is_no_upgrade(database):  # noqa: F811
    c, jobs = queued(database, Writer())
    url = loaded(c)
    ask(c, url)
    jobs[0]()
    assert "Sonnet report" not in c.get(url + "/report").text


def test_review_in_the_menu_opens_the_latest_finished_run(database):  # noqa: F811
    c, jobs = queued(database, FakeModel())
    url = loaded(c)
    assert c.get(url + "/review", follow_redirects=False).headers["location"] == url + "/ai"
    ask(c, url)
    jobs[0]()
    assert c.get(url + "/review", follow_redirects=False).headers["location"] == url + "/ai?run=1"
    assert f'href="{url}/review"' in c.get(url).text


def test_cases_can_be_searched_by_reference(database):  # noqa: F811
    c, _ = queued(database, FakeModel())
    loaded(c)
    assert "SC-TEST-001" in c.get("/cases?q=test-001").text
    page = c.get("/cases?q=nothing").text
    assert "SC-TEST-001" not in page and "No case matches" in page


def test_the_report_says_what_is_ready(database):  # noqa: F811
    c, jobs = queued(database, FakeModel())
    url = loaded(c)
    ask(c, url)
    jobs[0]()
    assert "1 finding still to review" in c.get(url + "/report").text
    c.post(f"{url}/ai/findings/1", data={"csrf": csrf(c), "verdict": "confirmed"})
    page = c.get(url + "/report").text
    assert "Findings reviewed" in page and "still to review" not in page


def test_fonts_are_served_by_phoenix_itself(database):  # noqa: F811
    c, _ = queued(database, FakeModel())
    sheet = c.get("/static/style.css").text
    assert "fonts.googleapis" not in sheet and "/static/fonts/inter-400.woff2" in sheet
    assert c.get("/static/fonts/inter-400.woff2").status_code == 200


@pytest.mark.parametrize("role, allowed", [("examiner", False), ("admin", True)])
def test_only_an_admin_can_have_sonnet_read_a_whole_analysis(database, role, allowed):  # noqa: F811
    create_user(database, "boss", PASSWORD, role="admin")   # or startup makes the only user an admin
    create_user(database, "examiner", PASSWORD, role=role)
    c = TestClient(create_app(database, claude=Named("claude-cheap"), writer=Named("claude-dear"),
                              launch=lambda job: None), base_url="https://testserver")
    c.database = database
    url = loaded(c)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    assert ('value="claude_deep"' in c.get(url + "/ai").text) is allowed
    reply = ask(c, url, engine="claude_deep", confirm="yes")
    assert reply.status_code == (303 if allowed else 403)
