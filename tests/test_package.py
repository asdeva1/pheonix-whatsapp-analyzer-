"""Whole-case export, then deleting the media from the server. Synthetic data only."""
import io
import zipfile

from fastapi.testclient import TestClient

from app.cli import create_user
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_flow import PHOTO, MediaConnector, acquire, make_app


def setup(database):  # noqa: F811
    c = make_app(database, connector=MediaConnector())
    return c, acquire(c, exclude="")


def export(c, url):
    got = c.post(url + "/package", data={"csrf": csrf(c)}, follow_redirects=False)
    assert got.status_code == 303, got.text
    with c.database.connect() as con:
        return con.execute("SELECT * FROM case_exports ORDER BY id DESC").fetchone()


def download(c, url, row):
    got = c.get(f"{url}/package/{row['id']}/download")
    assert got.status_code == 200
    return zipfile.ZipFile(io.BytesIO(got.content))


def delete(c, url, **over):
    data = {"csrf": csrf(c), "opened": "yes", "case_ref": "SC-TEST-001"} | over
    return c.post(url + "/package/delete-media", data=data, follow_redirects=False)


def stored(c):
    with c.database.connect() as con:
        return con.execute("SELECT COUNT(*) AS n FROM media WHERE data IS NOT NULL").fetchone()["n"]


def test_the_export_holds_every_kept_chat_with_its_media_and_hashes(database):  # noqa: F811
    c, url = setup(database)
    packed = download(c, url, export(c, url))
    names = packed.namelist()
    assert sum(n.startswith("chat-") for n in names) == 2 and "manifest.csv" in names
    assert any(n.startswith("consent-form") for n in names)
    photo = next(n for n in names if n.startswith("media/"))
    assert packed.read(photo) == PHOTO


def test_an_excluded_chat_is_not_exported(database):  # noqa: F811
    c, url = setup(database)
    with c.database.connect() as con:
        sample = con.execute("SELECT id FROM imports WHERE chat_name = 'Sample Vendor'").fetchone()["id"]
    c.post(url + "/exclude", data={"csrf": csrf(c), "chats": [sample], "reason": "private"})
    packed = download(c, url, export(c, url))
    assert not any(n.startswith("media/") for n in packed.namelist())
    assert "dabbulu" not in b"".join(packed.read(n) for n in packed.namelist()).decode("utf-8", "ignore")


def test_media_cannot_be_deleted_before_the_export_is_downloaded(database):  # noqa: F811
    c, url = setup(database)
    assert delete(c, url).status_code == 409
    export(c, url)
    assert delete(c, url).status_code == 409 and stored(c) == 1


def test_deleting_needs_the_box_and_the_case_number(database):  # noqa: F811
    c, url = setup(database)
    download(c, url, export(c, url))
    assert delete(c, url, opened="").status_code == 400
    assert delete(c, url, case_ref="WRONG").status_code == 400
    assert stored(c) == 1


def test_deleting_removes_the_files_but_keeps_messages_and_hashes(database):  # noqa: F811
    c, url = setup(database)
    chat = c.get(url + "/chat/1")
    c.post(url + "/chat/1/export", data={"csrf": csrf(c), "scope": "all", "media": "yes", "sheet": "yes"})
    row = export(c, url)
    download(c, url, row)
    messages = count(c, "messages")
    assert chat.status_code == 200 and delete(c, url).status_code == 303
    assert stored(c) == 0 and count(c, "messages") == messages and count(c, "media") == 2
    with c.database.connect() as con:
        kept = con.execute("SELECT sha256 FROM media WHERE mime = 'image/jpeg'").fetchone()["sha256"]
    assert len(kept) == 64
    assert not list((c.database.data_dir / "exports").glob("*.zip"))
    assert c.get(f"{url}/package/{row['id']}/download").status_code == 404
    assert "deleted from the server" in c.get(url + "/messages").text
    assert "Media deleted" in c.get(url + "/package").text
    again = c.post(url + "/chat/1/export", data={"csrf": csrf(c), "scope": "all", "media": "yes", "sheet": "yes"},
                   follow_redirects=False)
    assert again.status_code == 303, "a chat can still be exported without its deleted files"


def test_an_export_that_no_longer_covers_the_media_is_not_enough(database):  # noqa: F811
    c, url = setup(database)
    with c.database.connect() as con:
        sample = con.execute("SELECT id FROM imports WHERE chat_name = 'Sample Vendor'").fetchone()["id"]
    c.post(url + "/exclude", data={"csrf": csrf(c), "chats": [sample], "reason": "private"})
    download(c, url, export(c, url))
    c.post(url + "/exclude", data={"csrf": csrf(c)})   # the chat is back in the case
    assert delete(c, url).status_code == 409 and stored(c) == 1


def test_only_the_case_creator_or_an_admin_deletes(database):  # noqa: F811
    c, url = setup(database)
    download(c, url, export(c, url))
    create_user(database, "helper", PASSWORD, role="examiner")
    with database.connect() as con:
        con.execute("UPDATE cases SET created_by = 'someone-else'")
        con.execute("UPDATE users SET role = 'examiner' WHERE username = 'examiner'")
        con.execute("INSERT INTO case_members (case_id, user_id) SELECT 1, id FROM users WHERE username = 'helper'")
    other = TestClient(c.app, base_url="https://testserver")
    other.database = database
    other.post("/login", data={"username": "helper", "password": PASSWORD})
    assert delete(other, url).status_code == 403 and stored(c) == 1
