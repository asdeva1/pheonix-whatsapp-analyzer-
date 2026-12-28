"""Low-cost reading: estimate shown before anything is read, and a limit on how much is read."""
from app import ai, cost, llm
from test_ai import FakeModel, ask, loaded
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from app.cli import create_user
from app.main import create_app
from fastapi.testclient import TestClient


class Cloud(FakeModel):
    name, engine, vision, chunk_bytes = "claude-haiku-5-5", "claude", True, 40000

    def ask(self, system, user, schema, attachments=()):
        if system == ai.EXPAND:
            self.prompts.append((system, user))
            return {"terms": ["quotation"]}
        return super().ask(system, user, schema)


def cloud_client(database, cloud):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database, claude=cloud, launch=lambda job: job()), base_url="https://testserver")
    c.database = database
    url = loaded(c)
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    return c, url


def test_haiku_is_the_default_reader_and_sonnet_the_writer(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-key")
    for name in ("CLAUDE_MODEL", "CLAUDE_READ_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert llm.Claude.from_env().name == "claude-haiku-5-5"
    assert llm.Claude.writer_from_env().name == "claude-sonnet-5-6"


def test_estimate_uses_the_price_of_the_model():
    haiku = cost.estimate("claude-haiku-5-5", 3_000_000, parts=1)
    sonnet = cost.estimate("claude-sonnet-5-6", 3_000_000, parts=1)
    assert 0.09 < haiku < 0.12 and abs(sonnet / haiku - 20) < 0.01
    assert cost.estimate("unknown-model", 1000, parts=1) is None
    assert cost.shown(0.0004) == "under $0.01" and cost.shown(0.234) == "about $0.23"


def test_nothing_is_read_until_the_examiner_accepts_the_estimate(database):  # noqa: F811
    cloud = Cloud()
    c, url = cloud_client(database, cloud)
    page = ask(c, url, engine="claude", mode="full")
    assert page.status_code == 200 and "Estimated credits" in page.text and "AI cost to you" in page.text and "Run analysis" in page.text
    assert cloud.prompts == [] and count(c, "ai_runs") == 0
    assert ask(c, url, engine="claude", mode="full", confirm="yes").status_code == 303
    assert count(c, "ai_runs") == 1


def test_quick_mode_keeps_the_search_words_from_the_estimate(database):  # noqa: F811
    cloud = Cloud()
    c, url = cloud_client(database, cloud)
    page = ask(c, url, engine="claude", mode="quick").text
    assert 'name="terms"' in page and "quotation" in page
    ask(c, url, engine="claude", mode="quick", confirm="yes", terms='["quotation"]')
    assert [p[0] for p in cloud.prompts].count(ai.EXPAND) == 1, "the search words are asked for once"


def test_a_limit_keeps_the_messages_that_match_best():
    rows = [{"id": n, "import_id": 1, "sender": "A", "body": "filler"} for n in range(40)]
    rows[5]["body"] = "money"
    rows[30]["body"] = "money cash"
    picked = ai.related(rows, ["money", "cash"], limit=7)
    assert [r["id"] for r in picked] == list(range(27, 34))
    assert len(ai.related(rows, ["money", "cash"])) == 14
