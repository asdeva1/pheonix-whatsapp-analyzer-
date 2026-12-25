"""The scan, ask and review flow: exclusions, media, watch triggers, Quick mode and Claude. Synthetic data only."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import llm, triggers
from app.cli import create_user
from app.main import create_app
from test_ai import FakeModel
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_chats import ready
from test_linked import INSIDE, FakeConnector

VENDOR, FAMILY = "911111111111@s.whatsapp.net", "912222222222@s.whatsapp.net"
PHOTO = b"\xff\xd8\xff synthetic photo"


def message(ts, body, **over):
    return {"ts": ts, "sender": "Sample Vendor", "from_me": False, "body": body, "kind": "text"} | over


class MediaConnector(FakeConnector):
    chats = [
        {"id": VENDOR, "name": "Sample Vendor", "messages": [
            message(INSIDE, "nenu 5000 dabbulu pampanu"),
            message(INSIDE + 60, "<image omitted> receipt", kind="media",
                    media={"ref": "photo", "mime": "image/jpeg", "name": "", "size": len(PHOTO)}),
            message(INSIDE + 120, "<audio omitted>", kind="media",
                    media={"ref": "gone", "mime": "audio/ogg", "name": "", "size": 5})]},
        {"id": FAMILY, "name": "Family", "messages": [message(INSIDE, "private family talk")]}]

    def collect(self, case_id, chats):
        return [c for c in self.chats if c["id"] in chats]

    def media(self, case_id, ref):
        return PHOTO if ref == "photo" else None


def make_app(database, **kw):  # noqa: F811
    create_user(database, "examiner", PASSWORD)
    app = create_app(database, launch=lambda job: job(), **kw)
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    return c


def acquire(c, exclude="", chats=(VENDOR, FAMILY)):
    url = ready(c)
    token = csrf(c)
    c.post(url + "/link", data={"csrf": token, "holder_scans": "yes", "exclude": exclude})
    response = c.post(url + "/link/collect", follow_redirects=False,
                      data={"csrf": token, "chats": list(chats), "in_scope": "yes"})
    assert response.status_code == 303 and response.headers["location"] == url + "/ai"
    return url


def ask(c, url, **over):
    data = {"csrf": csrf(c), "question": "Who sent money?"} | over
    return c.post(url + "/ai", data=data, follow_redirects=False)


def test_excluded_chats_are_never_stored(database):  # noqa: F811
    c = make_app(database, connector=MediaConnector())
    url = acquire(c, exclude="family")
    page = c.get(url + "/messages").text
    assert "dabbulu" in page and "private family talk" not in page


def test_media_is_stored_with_a_hash_and_served_only_to_the_case(database):  # noqa: F811
    c = make_app(database, connector=MediaConnector())
    url = acquire(c, exclude="Family")
    assert count(c, "media") == 2
    with c.database.connect() as con:
        rows = {r["mime"]: r for r in con.execute("SELECT * FROM media").fetchall()}
    assert len(rows["image/jpeg"]["sha256"]) == 64 and rows["audio/ogg"]["data"] is None
    got = c.get(f"{url}/media/{rows['image/jpeg']['message_id']}")
    assert got.content == PHOTO and got.headers["content-type"] == "image/jpeg"
    assert c.get(f"{url}/media/{rows['audio/ogg']['message_id']}").status_code == 404
    page = c.get(url + "/messages").text
    assert f'<img src="{url}/media/' in page and "no longer available" in page
    create_user(c.database, "other", PASSWORD, role="examiner")
    stranger = TestClient(c.app, base_url="https://testserver")
    stranger.post("/login", data={"username": "other", "password": PASSWORD})
    assert stranger.get(f"{url}/media/{rows['image/jpeg']['message_id']}").status_code == 404


def test_a_file_that_could_run_in_the_browser_is_only_downloaded(database):  # noqa: F811
    connector = MediaConnector()
    connector.chats = [{"id": VENDOR, "name": "V", "messages": [message(
        INSIDE, "<document omitted> x.html", kind="media",
        media={"ref": "photo", "mime": "text/html", "name": "x.html", "size": 5})]}]
    c = make_app(database, connector=connector)
    url = acquire(c)
    with c.database.connect() as con:
        row = con.execute("SELECT message_id FROM media").fetchone()
    got = c.get(f"{url}/media/{row['message_id']}")
    assert got.headers["content-type"] == "application/octet-stream"
    assert got.headers["content-disposition"].startswith("attachment")


def test_triggers_match_both_scripts_and_account_numbers():
    rules = triggers.DEFAULTS
    for text in ["nenu dabbulu pampanu", "డబ్బు పంపాను", "पैसे भेज दिए", "Rs. 500 paid"]:
        assert "Money" in triggers.matches(text, "text", rules), text
    assert "Account numbers" in triggers.matches("a/c 123456789012", "text", rules)
    assert "Secrecy" in triggers.matches("evariki cheppaku", "text", rules)
    assert triggers.matches("hours and yours", "text", rules) == []


def test_highlighting_never_lets_a_message_add_markup():
    out = str(triggers.highlight("<b>dabbulu</b>", "text", triggers.DEFAULTS))
    assert "<b>" not in out and "<mark>dabbulu</mark>" in out


def test_triggers_can_be_switched_and_added(database):  # noqa: F811
    c = make_app(database, connector=MediaConnector(), llm=FakeModel())
    url = acquire(c, exclude="Family")
    token = csrf(c)
    c.post(url + "/triggers", data={"csrf": token, "name": "Money", "active": "0"})
    c.post(url + "/triggers", data={"csrf": token, "add": "receipt"})
    with c.database.connect() as con:
        case = con.execute("SELECT id FROM cases").fetchone()["id"]
        active = {r["name"] for r in triggers.for_case(con, case) if r["active"]}
    assert "receipt" in active and "Money" not in active


def test_quick_mode_reads_only_related_messages(database):  # noqa: F811
    model = FakeModel()
    connector = MediaConnector()
    filler = [message(INSIDE + 200 + n, f"filler {n}") for n in range(20)]
    connector.chats = [{"id": VENDOR, "name": "V", "messages":
                        [message(INSIDE, "nenu dabbulu pampanu")] + filler}]
    model.replies = [{"terms": ["dabbulu", "payment"]}, {"findings": []}]
    c = make_app(database, connector=connector, llm=model)
    url = acquire(c)
    ask(c, url, mode="quick")
    sent = model.prompts[1][1]
    assert "dabbulu" in sent and "filler 1" in sent and "filler 15" not in sent
    assert "Telugu" in model.prompts[1][0]
    with c.database.connect() as con:
        run = con.execute("SELECT * FROM ai_runs").fetchone()
    assert (run["mode"], run["messages"], run["selected"]) == ("quick", 21, 4)


class FakeClaude(FakeModel):
    name, engine, vision, chunk_bytes = "claude-test", "claude", True, 40000

    def __init__(self):
        super().__init__()
        self.attachments = []

    def ask(self, system, user, schema, attachments=()):
        self.attachments += list(attachments)
        return super().ask(system, user, schema)


def test_claude_is_used_only_after_cloud_consent(database):  # noqa: F811
    cloud = FakeClaude()
    c = make_app(database, connector=MediaConnector(), claude=cloud)
    url = acquire(c, exclude="Family")
    assert ask(c, url, engine="claude").status_code == 409
    assert cloud.prompts == []
    assert c.post(url + "/cloud", data={"csrf": csrf(c)}).status_code == 400
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    assert ask(c, url, engine="claude", confirm="yes").status_code == 303
    assert [a[1:] for a in cloud.attachments] == [("image/jpeg", PHOTO)]
    assert "cloud_ai.allowed" in c.get("/audit").text
    c.post(url + "/cloud", data={"csrf": csrf(c), "withdraw": "yes"})
    assert ask(c, url, engine="claude").status_code == 409


def test_claude_client_sends_images_and_reads_json(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["content-length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"stop_reason": "end_turn", "content": [
                {"type": "thinking", "thinking": ""}, {"type": "text", "text": '{"findings": []}'}]}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-key")
    client = llm.Claude.from_env()
    client.url = f"http://127.0.0.1:{server.server_port}"
    schema = {"type": "object", "properties": {"findings": {"type": "array", "items": {
        "type": "object", "properties": {}}}}}
    assert client.ask("s", "u", schema, [(7, "image/jpeg", PHOTO)]) == {"findings": []}
    server.shutdown()
    headers, body = seen[0]
    headers = {k.lower(): v for k, v in headers.items()}
    assert headers["x-api-key"] == "synthetic-key" and headers["anthropic-version"]
    assert body["model"] == "claude-haiku-5-5"
    assert [b["type"] for b in body["messages"][0]["content"]] == ["text", "text", "image"]
    sent = body["output_config"]["format"]["schema"]
    assert sent["additionalProperties"] is False
    assert sent["properties"]["findings"]["items"]["additionalProperties"] is False


def test_no_key_means_no_claude(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert llm.Claude.from_env() is None


def test_withdrawing_consent_stops_a_claude_run_before_it_sends(database):  # noqa: F811
    cloud, jobs = FakeClaude(), []
    create_user(database, "examiner", PASSWORD)
    app = create_app(database, connector=MediaConnector(), claude=cloud, launch=jobs.append)
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    url = acquire(c, exclude="Family")
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    assert ask(c, url, engine="claude", confirm="yes").status_code == 303
    c.post(url + "/cloud", data={"csrf": csrf(c), "withdraw": "yes"})
    jobs[-1]()   # the question; jobs[0] is the file copy
    assert cloud.prompts == []
    assert "withdrawn" in c.get(url + "/ai?run=1").text


def test_a_running_analysis_can_be_stopped(database):  # noqa: F811
    model, jobs = FakeModel(), []
    create_user(database, "examiner", PASSWORD)
    app = create_app(database, connector=MediaConnector(), llm=model, launch=jobs.append)
    c = TestClient(app, base_url="https://testserver")
    c.database = database
    url = acquire(c, exclude="Family")
    ask(c, url, mode="quick")
    page = c.get(url + "/ai?run=1").text
    assert "Quick mode" in page and ">Stop</button>" in page
    c.post(url + "/ai/runs/1/stop", data={"csrf": csrf(c)})
    jobs[0]()
    assert model.prompts == []
    with c.database.connect() as con:
        assert con.execute("SELECT status FROM ai_runs").fetchone()["status"] == "stopped"
