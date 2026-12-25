"""Background file copy with progress and resume. Synthetic data only."""
import pytest
from fastapi.testclient import TestClient

from app.connector import ConnectorError
from app.main import create_app
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_chats import ready
from test_linked import INSIDE, FakeConnector, collect, start

CHAT = "911111111111@s.whatsapp.net"


def message(ts, ref, body="<image omitted>"):
    return {"ts": ts, "sender": "Sample Vendor", "from_me": False, "body": body, "kind": "media",
            "media": {"ref": ref, "mime": "image/jpeg", "name": f"{ref}.jpg", "size": 3}}


class Files(FakeConnector):
    def __init__(self):
        super().__init__()
        # two files in the same second with the same words, like a photo album
        self.messages = [message(INSIDE, "old"), message(INSIDE + 60, "a"), message(INSIDE + 60, "b")]
        self.asked, self.dies_after = [], None

    def collect(self, case_id, chats):
        return [{"id": CHAT, "name": "Sample Vendor", "messages": self.messages}]

    def media(self, case_id, ref):
        if self.dies_after is not None and len(self.asked) >= self.dies_after:
            self.state = None
            raise ConnectorError("gone")
        self.asked.append(ref)
        return None if ref == "old" else ref.encode()


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr("app.linked.WORKERS", 1)
    return Files()


def app_client(database, fake, launch):  # noqa: F811
    from app.cli import create_user
    create_user(database, "examiner", PASSWORD)
    c = TestClient(create_app(database, connector=fake, launch=launch), base_url="https://testserver")
    c.database = database
    url = ready(c)
    start(c, url)
    return c, url


def progress(c, url):
    return c.get(url + "/link/progress").json()


def rows(c, sql):
    with c.database.connect() as con:
        return [tuple(r) for r in con.execute(sql).fetchall()]


def test_the_question_screen_opens_before_files_are_copied(database, fake):  # noqa: F811
    jobs = []
    c, url = app_client(database, fake, jobs.append)
    assert collect(c, url).headers["location"].endswith("/ai")
    assert count(c, "messages") == 3 and fake.asked == [] and fake.stopped == []
    seen = progress(c, url)
    assert (seen["state"], seen["total"], seen["done"]) == ("running", 3, 0)
    jobs[0]()
    assert fake.asked[-1] == "old"                        # newest first
    seen = progress(c, url)
    assert (seen["state"], seen["done"], seen["copied"], seen["missing"]) == ("finished", 3, 2, 1)
    assert len(fake.stopped) == 1                         # unlinked only after the files
    assert "media.acquired" in c.get("/audit").text


def test_a_lost_link_pauses_instead_of_marking_files_missing(database, fake):  # noqa: F811
    fake.dies_after = 1
    c, url = app_client(database, fake, lambda job: job())
    collect(c, url)
    seen = progress(c, url)
    assert (seen["state"], seen["done"]) == ("paused", 1) and count(c, "media") == 1


def test_resume_copies_only_what_is_left_and_to_the_right_message(database, fake):  # noqa: F811
    jobs = []
    c, url = app_client(database, fake, jobs.append)
    collect(c, url)
    # the server restarts after one file: the job is gone, the phone is still linked
    with c.database.connect() as con:
        con.execute("DELETE FROM copy_jobs")
        con.execute("INSERT INTO media (message_id, case_id, name, mime, size, sha256, data) "
                    "SELECT id, case_id, 'old.jpg', 'image/jpeg', 0, '', NULL FROM messages ORDER BY id LIMIT 1")
    fake.state = {"state": "ready", "count": 3, "error": "", "chats": []}
    assert "Finish copying files" in c.get(url + "/link").text
    c2 = TestClient(create_app(c.database, connector=fake, launch=lambda job: job()),
                    base_url="https://testserver", cookies=c.cookies)
    c2.post(url + "/link/resume", data={"csrf": csrf(c2)}, follow_redirects=False)
    assert sorted(fake.asked) == ["a", "b"] and count(c, "messages") == 3
    assert rows(c, "SELECT name FROM media ORDER BY message_id") == [("old.jpg",), ("a.jpg",), ("b.jpg",)]
    assert progress(c2, url)["state"] == "finished"


def test_stopping_ends_the_copy_and_unlinks(database, fake):  # noqa: F811
    jobs = []
    c, url = app_client(database, fake, jobs.append)
    collect(c, url)
    c.post(url + "/link/cancel", data={"csrf": csrf(c)}, follow_redirects=False)
    jobs[0]()
    assert fake.asked == [] and len(fake.stopped) == 1 and progress(c, url)["state"] == "stopped"


def test_progress_needs_access_to_the_case(database, fake):  # noqa: F811
    c, url = app_client(database, fake, lambda job: None)
    c.cookies.clear()
    assert c.get(url + "/link/progress", follow_redirects=False).status_code in (303, 401, 404)
