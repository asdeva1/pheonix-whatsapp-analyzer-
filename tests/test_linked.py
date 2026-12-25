"""Synthetic data only. FakeConnector stands in for the Node connector."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from test_app import PASSWORD, client, consent, count, csrf, database, login, make_case  # noqa: F401
from test_chats import ready

# make_case() consents to a range in 2026; 1791948720 is 2026-10-14 09:02:00 in Asia/Kolkata
INSIDE = 1791948720
CHATS = [{"id": "911111111111@s.whatsapp.net", "name": "Sample Vendor", "messages": [
    {"ts": INSIDE, "sender": "Sample Vendor (+911111111111)", "from_me": False, "body": "quotation", "kind": "text"},
    {"ts": INSIDE + 60, "sender": "", "from_me": True, "body": "noted", "kind": "text"},
    {"ts": 1000, "sender": "x", "from_me": False, "body": "ancient", "kind": "text"}]}]


class FakeConnector:
    def __init__(self):
        self.started, self.stopped, self.state, self.unlinks = [], [], None, True

    def start(self, case_id, since, until, number):
        self.started.append((case_id, since, until, number))
        self.state = {"state": "waiting_qr", "count": 0, "chats": [], "error": ""}

    def status(self, case_id):
        return self.state

    def qr(self, case_id):
        return b"<svg xmlns='http://www.w3.org/2000/svg'/>"

    def collect(self, case_id, chats):
        return [c for c in CHATS if c["id"] in chats]

    def stop(self, case_id):
        self.stopped.append(case_id)
        self.state = None
        return self.unlinks


@pytest.fixture
def fake():
    return FakeConnector()


@pytest.fixture
def client(database, fake):  # noqa: F811
    from app.cli import create_user
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database, connector=fake, launch=lambda job: job()), base_url="https://testserver")
    c.database = database
    return c


def start(client, url, **over):
    data = {"csrf": csrf(client), "holder_scans": "yes"} | over
    return client.post(url + "/link", data=data, follow_redirects=False)


def collect(client, url, **over):
    data = {"csrf": csrf(client), "chats": [CHATS[0]["id"]], "in_scope": "yes"} | over
    return client.post(url + "/link/collect", data=data, follow_redirects=False)


def test_linking_needs_consent(client, fake):
    url = ready(client, with_consent=False)
    assert start(client, url).status_code == 409
    assert fake.started == []


def test_linking_needs_the_holder_confirmation(client, fake):
    url = ready(client)
    assert start(client, url, holder_scans="").status_code == 400
    assert fake.started == []


def test_start_passes_the_consented_range_and_shows_the_qr(client, fake):
    url = ready(client)
    assert start(client, url).status_code == 303
    (_, since, until, number), = fake.started
    assert since < INSIDE < until and number == "919000000000"
    page = client.get(url + "/link").text
    assert "/link/qr.svg" in page and 'http-equiv="refresh"' in page
    assert client.get(url + "/link/qr.svg").headers["content-type"].startswith("image/svg+xml")


def test_chats_are_listed_for_selection_when_ready(client, fake):
    url = ready(client)
    start(client, url)
    fake.state = {"state": "ready", "count": 2, "error": "",
                  "chats": [{"id": CHATS[0]["id"], "name": "Sample Vendor", "count": 2}]}
    page = client.get(url + "/link").text
    assert "Sample Vendor" in page and 'http-equiv="refresh"' not in page


def test_collect_stores_in_range_messages_then_unlinks(client, fake):
    url = ready(client)
    start(client, url)
    response = collect(client, url)
    assert response.status_code == 303
    assert count(client, "messages") == 2 and len(fake.stopped) == 1
    page = client.get(url + "/messages").text
    assert "quotation" in page and "ancient" not in page and "HASH MISMATCH" not in page
    assert "2026-10-14 09:02:00" in page and "Sample Person" in page and "Linked device" in page
    audit = client.get("/audit").text
    assert "link.started" in audit and "chat.acquired" in audit and "link.unlinked" in audit


def test_collect_needs_the_scope_confirmation(client, fake):
    url = ready(client)
    start(client, url)
    assert collect(client, url, in_scope="").status_code == 400
    assert count(client, "messages") == 0


def test_warns_when_the_phone_must_unlink_by_hand(client, fake):
    url = ready(client)
    start(client, url)
    fake.unlinks = False
    target = collect(client, url).headers["location"]
    assert "Remove it on the phone" in client.get(target).text


def test_cancel_unlinks(client, fake):
    url = ready(client)
    start(client, url)
    client.post(url + "/link/cancel", data={"csrf": csrf(client)}, follow_redirects=False)
    assert len(fake.stopped) == 1


def test_without_a_connector_the_page_says_so(database):  # noqa: F811
    from app.cli import create_user
    create_user(database, "examiner", PASSWORD)
    plain = TestClient(create_app(database), base_url="https://testserver")
    url = ready(plain)
    assert "not available on this server" in plain.get(url + "/link").text
    assert start(plain, url).status_code == 409
