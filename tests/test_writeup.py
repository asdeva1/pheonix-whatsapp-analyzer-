"""The report follows one question: a written analysis of confirmed findings, not a list of every chat."""
import json

from app import writeup
from app.cli import create_user
from app.main import create_app
from fastapi.testclient import TestClient
from test_ai import FakeModel, ask, loaded
from test_app import PASSWORD, csrf, database  # noqa: F401
from test_chats import upload


class Writer(FakeModel):
    def ask(self, system, user, schema, attachments=()):
        if system != writeup.SYSTEM:
            return super().ask(system, user, schema)
        self.prompts.append((system, user))
        return {"summary": "A quotation was shared.",
                "findings": [{"number": 1, "why": "Answers the question", "support": "Direct"}],
                "people": [{"name": "Invented Person", "role": "nobody"}],
                "timeline": [{"when": "1 Oct", "event": "Quotation sent", "messages": ["MSG-000002"]},
                             {"when": "2 Oct", "event": "Made up event", "messages": ["MSG-999999"]}],
                "money": [], "translations": [{"message": "MSG-000002", "english": "Sharing it today"}],
                "other_explanations": ["Ordinary business"], "gaps": ["Attachment not seen"]}


def prepared(database):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    writer = Writer()
    c = TestClient(create_app(database, llm=writer, launch=lambda job: job()), base_url="https://testserver")
    c.database = database
    url = loaded(c)
    upload(c, url, chat_name="Unrelated family chat",
           content="01/10/2026, 09:00 - Cara: lunch at home\n", date_order="dmy")
    ask(c, url)
    with database.connect() as con:
        finding = con.execute("SELECT id FROM ai_findings").fetchone()["id"]
    c.post(f"{url}/ai/findings/{finding}", data={"csrf": csrf(c), "verdict": "confirmed"})
    return c, url, writer, finding


def write(c, url):
    return c.post(url + "/report", data={"csrf": csrf(c), "run": 1}, follow_redirects=False)


def test_only_chats_with_evidence_are_listed_and_the_rest_go_in_an_annex(database):  # noqa: F811
    c, url, _, _ = prepared(database)
    page = c.get(url + "/report").text
    assert "Question examined" in page and "What was shared?" in page
    assert "Unrelated family chat" not in page
    assert "2 chats acquired" in page
    assert "Unrelated family chat" in c.get(url + "/report?annex=1").text


def test_the_written_analysis_uses_only_confirmed_evidence(database):  # noqa: F811
    c, url, writer, _ = prepared(database)
    assert write(c, url).status_code == 303
    sent = writer.prompts[-1][1]
    assert "quotation" in sent and "lunch at home" not in sent
    page = c.get(url + "/report?run=1").text
    for wanted in ("A quotation was shared.", "Answers the question", "Quotation sent", "Sharing it today",
                   "Ordinary business", "Attachment not seen", "drafted by AI"):
        assert wanted in page, wanted
    assert "Made up event" not in page and "Invented Person" not in page


def test_a_written_analysis_is_dropped_when_the_confirmed_findings_change(database):  # noqa: F811
    c, url, _, finding = prepared(database)
    write(c, url)
    c.post(f"{url}/ai/findings/{finding}", data={"csrf": csrf(c), "verdict": "rejected"})
    page = c.get(url + "/report?run=1").text
    assert "A quotation was shared." not in page
    assert write(c, url).status_code == 409, "nothing confirmed, nothing to write"
