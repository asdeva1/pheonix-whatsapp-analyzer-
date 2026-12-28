"""Whole-case export, the thing that must exist before a case is deleted. Synthetic data only."""
import io
import zipfile

from test_app import csrf, database  # noqa: F401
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
