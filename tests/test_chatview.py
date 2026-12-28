"""Findings that open the chat, and the hashed export. Synthetic data only."""
import csv
import hashlib
import io
import re
import zipfile

from fastapi.testclient import TestClient

from app.cli import create_user
from test_ai import FakeModel, ask, client, loaded, model  # noqa: F401
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_flow import MediaConnector, PHOTO, acquire, make_app

SHA = re.compile(r"[0-9a-f]{64}")


def reviewed(client):  # noqa: F811
    url = loaded(client)
    ask(client, url)
    page = client.get(url + "/ai?run=1").text
    link = re.search(r'href="(%s/chat/\d+\?finding=\d+)#m(\d+)"' % url, page)
    return url, link


def export(c, chat, **over):
    data = {"csrf": csrf(c), "scope": "all", "media": "yes", "readable": "yes", "sheet": "yes"} | over
    return c.post(chat + "/export", data=data, follow_redirects=False)


def package(c, url):
    got = c.get(url + "/download")
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    return got.content, zipfile.ZipFile(io.BytesIO(got.content))


def test_each_finding_opens_its_chat_with_the_cited_messages_marked(client):  # noqa: F811
    url, link = reviewed(client)
    assert link, "a finding has a View chat link"
    assert "View chat" in client.get(url + "/ai?run=1").text
    page = client.get(link[1].replace("&amp;", "&")).text
    assert f'id="m{link[2]}"' in page and "used in this finding" in page
    assert "Sharing the revised quotation today." in page and "Export chat" in page
    assert "hashes verified" in page
    assert "chat.viewed" in client.get("/audit").text


def test_searching_a_chat(client):  # noqa: F811
    url, _ = reviewed(client)
    page = client.get(url + "/chat/1?q=quotation").text
    assert "match" in page and 'class="bubble hit' in page
    assert "No message matches" in client.get(url + "/chat/1?q=zzzz").text


def test_another_case_cannot_open_the_chat(client):  # noqa: F811
    url, _ = reviewed(client)
    assert client.get(url + "/chat/999").status_code == 404
    create_user(client.database, "other", PASSWORD)
    stranger = TestClient(client.app, base_url="https://testserver")
    stranger.post("/login", data={"username": "other", "password": PASSWORD})
    assert stranger.get(url + "/chat/1").status_code == 404
    assert stranger.get(url + "/exports/1/download").status_code == 404


def test_the_export_carries_hashes_that_match_its_files(client):  # noqa: F811
    url, _ = reviewed(client)
    response = export(client, url + "/chat/1")
    assert response.status_code == 303
    made = response.headers["location"]
    page = client.get(made).text
    data, archive = package(client, made)
    assert hashlib.sha256(data).hexdigest() in page
    listed = {r["file"]: r["sha256"] for r in csv.DictReader(io.StringIO(archive.read("manifest.csv").decode("utf-8-sig")))}
    assert set(listed) == set(archive.namelist()) - {"manifest.csv"} and {"chat.html", "messages.csv"} <= set(listed)
    for name, digest in listed.items():
        assert hashlib.sha256(archive.read(name)).hexdigest() == digest
    rows = list(csv.DictReader(io.StringIO(archive.read("messages.csv").decode("utf-8-sig"))))
    assert len(rows) == 6 and all(SHA.fullmatch(r["sha256"]) for r in rows)
    assert "chat.exported" in client.get("/audit").text
    certificate = client.get(made + "/certificate").text
    assert hashlib.sha256(data).hexdigest() in certificate and "examiner" in certificate


def test_only_the_cited_messages_can_be_exported(client):  # noqa: F811
    url, _ = reviewed(client)
    made = export(client, url + "/chat/1", scope="cited", finding="1").headers["location"]
    _, archive = package(client, made)
    assert len(archive.read("messages.csv").decode("utf-8-sig").strip().splitlines()) == 2


def test_checking_a_file_against_its_hash(client):  # noqa: F811
    url, _ = reviewed(client)
    made = export(client, url + "/chat/1").headers["location"]
    data, _ = package(client, made)
    good = client.post(made + "/check", data={"csrf": csrf(client)}, files={"file": ("a.zip", data)})
    assert "Matches" in good.text
    bad = client.post(made + "/check", data={"csrf": csrf(client)}, files={"file": ("a.zip", data + b"x")})
    assert "Does not match" in bad.text
    pasted = client.post(made + "/check", data={"csrf": csrf(client), "digest": hashlib.sha256(data).hexdigest().upper()})
    assert "Matches" in pasted.text


def test_a_changed_package_is_not_handed_out(client, database):  # noqa: F811
    url, _ = reviewed(client)
    made = export(client, url + "/chat/1").headers["location"]
    stored, = (database.data_dir / "exports").glob("*.zip")
    stored.write_bytes(stored.read_bytes() + b"x")
    assert client.get(made + "/download").status_code == 409
    assert "export.hash_mismatch" in client.get("/audit").text


def test_a_formula_in_a_message_stays_text_in_the_spreadsheet(client):  # noqa: F811
    from test_chats import ready, upload
    url = ready(client)
    upload(client, url, content=b'14/10/2026, 10:00 - Sample: =HYPERLINK("http://example.invalid")\n')
    made = export(client, url + "/chat/1").headers["location"]
    _, archive = package(client, made)
    row, = csv.DictReader(io.StringIO(archive.read("messages.csv").decode("utf-8-sig")))
    assert row["message"].startswith("'=")


def test_media_files_are_in_the_package(database):  # noqa: F811
    c = make_app(database, connector=MediaConnector())
    url = acquire(c, exclude="Family")
    made = export(c, url + "/chat/1").headers["location"]
    _, archive = package(c, made)
    photo, = [n for n in archive.namelist() if n.startswith("media/")]
    assert archive.read(photo) == PHOTO and photo in archive.read("chat.html").decode()
    made = export(c, url + "/chat/1", media="").headers["location"]
    assert not [n for n in zipfile.ZipFile(io.BytesIO(c.get(made + "/download").content)).namelist()
                if n.startswith("media/")]


def test_every_link_on_the_export_page_works(client):  # noqa: F811
    """Follow the page's own addresses: a hand-typed address cannot catch a broken button."""
    url, _ = reviewed(client)
    made = export(client, url + "/chat/1").headers["location"]
    page = client.get(made).text.split("<main>")[1]
    download = re.search(r'href="([^"]+)">(?:(?!</a>).)*Download \.zip', page, re.S)[1]
    certificate = re.search(r'href="([^"]+)">Hash certificate', page)[1]
    check = re.search(r'action="([^"]+/check)"', page)[1]
    assert client.get(download).headers["content-type"] == "application/zip"
    assert client.get(certificate).status_code == 200
    assert client.post(check, data={"csrf": csrf(client), "digest": "0" * 64}).status_code == 200
