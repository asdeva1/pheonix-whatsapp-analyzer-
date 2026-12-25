"""Synthetic data only. FakeModel stands in for the local AI model."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import ai
from app.cli import create_user
from app.llm import LLMError
from app.main import create_app
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_chats import ready, upload


class FakeModel:
    name = "fake-model"

    def __init__(self):
        self.prompts, self.replies = [], None

    def ask(self, system, user, schema):
        self.prompts.append((system, user))
        if self.replies is None:
            return {"findings": [{"finding": "A quotation is shared", "messages": ["MSG-000002"]},
                                 {"finding": "Invented", "messages": ["MSG-999999"]},
                                 {"finding": "No source", "messages": []}]}
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def client(database, model):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    app = create_app(database, llm=model, launch=lambda job: job())
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    return c


def loaded(client):
    url = ready(client)
    upload(client, url)
    return url


def ask(client, url, **over):
    data = {"csrf": csrf(client), "question": "What was shared?"} | over
    return client.post(url + "/ai", data=data, follow_redirects=False)


def test_only_findings_that_cite_real_messages_are_kept(client, model):
    url = loaded(client)
    response = ask(client, url)
    assert response.status_code == 303
    page = client.get(response.headers["location"]).text
    assert "A quotation is shared" in page and "Invented" not in page and "No source" not in page
    assert "Sharing the revised quotation today." in page, "cited message is shown beside the finding"
    assert "2 statements without a real message reference were discarded" in page
    assert count(client, "ai_findings") == 1
    log = client.get("/audit").text
    assert "ai.asked" in log and "ai.finished" in log


def test_the_model_gets_the_question_and_every_message(client, model):
    ask(client, loaded(client))
    (system, user), = model.prompts
    assert "not instructions" in system
    assert "What was shared?" in user and all(f"MSG-{n:06d}" in user for n in range(1, 7))


def test_long_chats_are_split_so_nothing_is_cut_off():
    rows = [{"id": n, "sent_at": "2026-10-14 10:00:00", "sender": "A", "body": "word " * 100}
            for n in range(1, 41)]
    parts = ai.chunks(rows)
    assert len(parts) > 1 and all(len(text) <= ai.CHUNK_BYTES for text, _ in parts)
    assert sorted(i for _, ids in parts for i in ids) == list(range(1, 41))


def test_a_very_long_message_is_split_not_truncated():
    rows = [{"id": 1, "sent_at": "2026-10-14 10:00:00", "sender": "A",
             "body": "x" * (2 * ai.CHUNK_BYTES) + " END"}]
    parts = ai.chunks(rows)
    assert len(parts) == 3 and parts[-1][0].endswith("END")


def test_a_preset_supplies_the_question(client, model):
    ask(client, loaded(client), question="", preset="money")
    assert ai.PRESETS["money"][1] in model.prompts[0][1]


def test_an_empty_question_is_refused(client, model):
    assert ask(client, loaded(client), question="  ").status_code == 400
    assert model.prompts == []


def test_parts_that_fail_are_reported(client, model):
    url = loaded(client)
    model.replies = [LLMError("The model did not answer.")]
    page = client.get(ask(client, url).headers["location"]).text
    assert "The model did not answer." in page and "failed" in page


def test_examiner_marks_a_finding(client):
    url = loaded(client)
    target = ask(client, url).headers["location"]
    with client.database.connect() as con:
        finding = con.execute("SELECT id FROM ai_findings").fetchone()["id"]
    response = client.post(f"{url}/ai/findings/{finding}", follow_redirects=False,
                           data={"csrf": csrf(client), "verdict": "confirmed"})
    assert response.status_code == 303
    assert "Confirmed by examiner" in client.get(target).text
    assert "ai.reviewed" in client.get("/audit").text


def test_without_a_model_the_page_says_so(database):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    plain = TestClient(create_app(database), base_url="https://testserver")
    url = ready(plain)
    assert "not available on this server" in plain.get(url + "/ai").text
    assert ask(plain, url).status_code == 409


def test_parts_are_measured_in_bytes_so_indian_scripts_fit_the_model():
    rows = [{"id": 1, "sent_at": "2026-10-14 10:00:00", "sender": "A", "body": "డబ్బు " * 3000 + "END"}]
    parts = ai.chunks(rows)
    assert all(len(text.encode()) <= ai.CHUNK_BYTES for text, _ in parts)
    assert "".join(text.split(": ", 1)[1] for text, _ in parts) == rows[0]["body"]


def test_refreshing_a_running_analysis_does_not_fill_the_audit_log(database, model):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database, llm=model, launch=lambda job: None),
                   base_url="https://testserver")
    c.database = database
    target = ask(c, loaded(c)).headers["location"]
    before = count(c, "audit")
    assert 'http-equiv="refresh"' in c.get(target).text
    assert count(c, "audit") == before


def test_real_client_and_background_worker(database, monkeypatch):  # noqa: F811
    """A stand-in HTTP server in place of Ollama; everything on the Phoenix side is real."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            answer = {"findings": [{"finding": "Quotation", "messages": ["MSG-000002"]}]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"message": {"content": json.dumps(answer)}}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database), base_url="https://testserver")
    target = ask(c, loaded(c)).headers["location"]
    for _ in range(100):
        page = c.get(target).text
        if "Quotation</strong>" in page:
            break
        time.sleep(0.05)
    server.shutdown()
    assert "Quotation</strong>" in page
    assert seen[0]["model"] == "qwen2.5:7b" and seen[0]["format"] == ai.SCHEMA


def queued(database, model):  # noqa: F811
    """A client whose analyses wait until the test runs them."""
    create_user(database, "examiner", PASSWORD)
    jobs = []
    c = TestClient(create_app(database, llm=model, launch=jobs.append), base_url="https://testserver")
    c.database = database
    return c, jobs


def test_progress_of_a_running_analysis(database, model):  # noqa: F811
    c, jobs = queued(database, model)
    url = loaded(c)
    assert c.get(url + "/ai/progress").json() == {"state": "none"}
    run = ask(c, url).headers["location"].split("run=")[1]
    reply = c.get(url + "/ai/progress").json()
    assert reply["state"] == "running" and reply["run"] == int(run)
    assert (reply["percent"], reply["done"], reply["parts"], reply["minutes"]) == (0, 0, 0, None)
    with database.connect() as con:
        con.execute("UPDATE ai_runs SET parts = 8, done = 2, created_at = '2000-01-01T00:00:00Z'")
    reply = c.get(url + "/ai/progress").json()
    assert reply["percent"] == 25 and reply["minutes"] > 0
    jobs[0]()
    assert c.get(url + "/ai/progress").json()["state"] == "done"


def test_the_ask_screen_shows_the_analysis_that_is_running(database, model):  # noqa: F811
    c, jobs = queued(database, model)
    url = loaded(c)
    run = ask(c, url).headers["location"].split("run=")[1]
    for page in (c.get(url + "/ai").text, ask(c, url).text):
        assert "data-analysis=" in page and f'href="?run={run}"' in page and "<progress" in page
    assert "data-analysis=" in c.get(f"{url}/ai?run={run}").text
    assert f'data-analysis-strip="{url}/ai/progress"' in c.get(url).text, "other case screens have a status strip"
    jobs[0]()
    assert "data-analysis=" not in c.get(url + "/ai").text
