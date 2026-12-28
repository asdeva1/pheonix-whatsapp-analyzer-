"""Neutral engine names, exclusion offered where chats are chosen, and the cases dashboard. Synthetic data only."""
from fastapi.testclient import TestClient

from app import audit
from app.cli import create_user
from app.engines import label
from app.llm import LLMError
from app.main import create_app
from test_ai import FakeModel, ask, client, loaded, model  # noqa: F401
from test_app import PASSWORD, consent, csrf, database, make_case  # noqa: F401
from test_chats import upload


class Cheap(FakeModel):
    name = "claude-haiku-5-5"


class Dear(FakeModel):
    name = "claude-sonnet-5-6"


def test_engines_have_product_names():
    assert label("claude-haiku-5-5") == "Phoenix Core"
    assert label("claude-sonnet-5-6") == "Phoenix Deep"
    assert label("qwen3:8b") == "Phoenix Local"


def test_no_page_tells_the_model_names(database):  # noqa: F811
    create_user(database, "boss", PASSWORD)
    cheap = Cheap()
    app = create_app(database, llm=FakeModel(), claude=cheap, writer=Dear(), launch=lambda job: job())
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    c.post("/login", data={"username": "boss", "password": PASSWORD})
    url = make_case(c).headers["location"]
    consent(c, url)
    upload(c, url)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    pages = [c.get(url + "/ai").text, ask(c, url, engine="claude").text]
    run = ask(c, url, engine="claude", confirm="yes").headers["location"]
    pages.append(c.get(run).text)
    c.post(url + "/ai/findings/1", data={"csrf": csrf(c), "verdict": "confirmed"})
    pages += [c.get(url + "/report").text, c.get("/admin").text, c.get("/credits").text, c.get("/platform").text]
    cheap.replies = [LLMError("Claude refused the request (400).")]
    failed = ask(c, url, engine="claude", confirm="yes").headers["location"]
    pages.append(c.get(failed).text)
    for page in pages:
        shown = page.lower()
        for word in ("haiku", "sonnet", "claude-", ">claude", "claude ·", "claude refused"):
            assert word not in shown, word
    assert "Phoenix Core" in pages[0] and "Phoenix Deep" in pages[0]


def test_exclusion_is_offered_wherever_chats_are_chosen(client):  # noqa: F811
    url = loaded(client)
    assert f'href="{url}/exclude"' in client.get(url + "/ai").text.split('name="chat"')[1].split("</form>")[0]
    assert f'href="{url}/exclude?chat=1"' in client.get(url + "/messages").text
    assert f'href="{url}/exclude?chat=1"' in client.get(url + "/chat/1").text
    page = client.get(url + "/exclude?chat=1").text
    assert 'value="1" checked' in page


def test_the_cases_dashboard_shows_where_each_case_stands(client):  # noqa: F811
    loaded(client)
    make_case(client, case_ref="FIR-NEW")
    page = client.get("/cases").text
    assert page.count('class="caserow"') == 2 and "6 messages" in page and "Needs consent" in page
    only = client.get("/cases?show=consent").text
    assert "FIR-NEW" in only and only.count('class="caserow"') == 1
    assert client.get("/cases?show=nonsense").text.count('class="caserow"') == 2


def keyed(database):  # noqa: F811
    """A case with cloud consent and both engines, signed in as the admin."""
    create_user(database, "boss", PASSWORD)
    app = create_app(database, claude=Cheap(), writer=Dear(), launch=lambda job: job())
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    c.post("/login", data={"username": "boss", "password": PASSWORD})
    url = make_case(c).headers["location"]
    consent(c, url)
    upload(c, url)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    return c, url


def test_page_source_does_not_name_the_supplier_in_engine_choices(database):  # noqa: F811
    c, url = keyed(database)
    pages = [c.get(url + "/ai").text, ask(c, url, engine="core").text, ask(c, url, engine="deep").text]
    assert 'value="core"' in pages[0] and 'value="deep"' in pages[0]
    assert 'name="engine" value="core"' in pages[1] and 'name="engine" value="deep"' in pages[2]
    for page in pages:
        assert "claude" not in page.lower()
    assert ask(c, url, engine="core", confirm="yes").status_code == 303
    assert ask(c, url, engine="deep", confirm="yes").status_code == 303


def test_audit_screen_shows_product_names_and_the_stored_record_is_unchanged(database):  # noqa: F811
    c, url = keyed(database)
    ask(c, url, engine="core", confirm="yes")
    c.post(url + "/ai/findings/1", data={"csrf": csrf(c), "verdict": "confirmed"})
    with database.connect() as con:
        audit.record(con, "boss", "report.written", "X run=1 model=claude-sonnet-5-6")
        audit.record(con, "boss", "report.written", "X run=1 model=qwen3:8b")
        audit.record(con, "boss", "report.sonnet", "X run=1")
    page = c.get("/audit").text
    for word in ("claude-", "sonnet", "haiku", "qwen"):
        assert word not in page.lower(), word
    assert "model=Phoenix Deep" in page and "model=Phoenix Local" in page and "report.deep" in page
    assert "Hash chain verified" in page
    with database.connect() as con:
        stored = [r["detail"] for r in con.execute("SELECT detail FROM audit WHERE action = 'report.written'")]
    assert any("claude-sonnet-5-6" in d for d in stored)
