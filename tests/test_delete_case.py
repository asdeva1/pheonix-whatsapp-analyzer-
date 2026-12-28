"""Deleting a case: the agency's admin only, after the export, leaving no case data behind. Synthetic data only."""
from fastapi.testclient import TestClient

from app.cli import create_user
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_flow import FakeClaude, MediaConnector, acquire, ask, make_app
from test_package import download, export

FILLED = ("messages", "imports", "media", "consents", "case_members", "case_exports", "exports", "exclusions",
          "copy_jobs", "case_triggers", "cloud_consents", "chat_exclusions", "ai_findings", "ai_reports")


def setup(database, **kw):  # noqa: F811
    connector = MediaConnector()
    c = make_app(database, connector=connector, **kw)
    with database.connect() as con:
        con.execute("UPDATE users SET role = 'admin'")
    return c, acquire(c, exclude=""), connector


def delete(c, url, **over):
    data = {"csrf": csrf(c), "reason": "Opened by mistake", "case_ref": "SC-TEST-001", "understood": "yes"} | over
    return c.post(url + "/delete", data=data, follow_redirects=False)


def exists(c, url):
    return c.get(url).status_code == 200


def test_the_case_page_offers_deleting_to_an_admin(database):  # noqa: F811
    c, url, _ = setup(database)
    assert "Delete this case" in c.get(url).text
    assert "Export the whole case and download it" in c.get(url + "/delete").text


def test_an_examiner_can_neither_see_nor_delete(database):  # noqa: F811
    c, url, _ = setup(database)
    download(c, url, export(c, url))
    with database.connect() as con:
        con.execute("UPDATE users SET role = 'examiner'")
    assert "Delete this case" not in c.get(url).text
    assert c.get(url + "/delete").status_code == 403
    assert delete(c, url).status_code == 403 and exists(c, url)


def test_another_agencys_admin_cannot_delete(database):  # noqa: F811
    c, url, _ = setup(database)
    create_user(database, "stranger", PASSWORD, role="admin")
    with database.connect() as con:
        org = con.execute("INSERT INTO organisations (name) VALUES ('Other') RETURNING id").fetchone()["id"]
        con.execute("UPDATE users SET org_id = ? WHERE username = 'stranger'", (org,))
    other = TestClient(c.app, base_url="https://testserver")
    other.post("/login", data={"username": "stranger", "password": PASSWORD})
    other.database = database
    assert delete(other, url).status_code == 404 and exists(c, url)


def test_a_case_with_messages_needs_a_downloaded_export_first(database):  # noqa: F811
    c, url, _ = setup(database)
    assert delete(c, url).status_code == 409
    export(c, url)
    assert delete(c, url).status_code == 409 and count(c, "messages") > 0


def test_an_empty_case_needs_no_export(database):  # noqa: F811
    c, url, _ = setup(database)
    with database.connect() as con:
        for table in ("media", "messages", "imports"):
            con.execute(f"DELETE FROM {table}")
    assert delete(c, url).status_code == 303 and not exists(c, url)


def test_it_needs_a_reason_the_case_number_and_the_box(database):  # noqa: F811
    c, url, _ = setup(database)
    download(c, url, export(c, url))
    for wrong in ({"reason": "  "}, {"case_ref": "WRONG"}, {"understood": ""}):
        assert delete(c, url, **wrong).status_code == 400, wrong
    assert exists(c, url)


def test_it_waits_for_linking_and_analysis_to_end(database):  # noqa: F811
    c, url, connector = setup(database)
    download(c, url, export(c, url))
    connector.state = {"state": "ready"}
    assert delete(c, url).status_code == 409
    connector.state = None
    with database.connect() as con:
        con.execute("INSERT INTO ai_runs (case_id, chat, question, model, prompt_version, status, created_by, "
                    "created_at) VALUES (1, 0, 'q', 'm', 'v', 'queued', 'examiner', '2026-01-01')")
    assert delete(c, url).status_code == 409 and exists(c, url)


def test_deleting_leaves_no_case_data_but_keeps_the_audit_record(database):  # noqa: F811
    c, url, _ = setup(database, claude=FakeClaude())
    c.post(url + "/cloud", data={"csrf": csrf(c), "confirm": "yes"})
    ask(c, url, engine="claude", confirm="yes")
    c.post(url + "/chat/1/export", data={"csrf": csrf(c), "scope": "all", "media": "yes", "sheet": "yes"})
    download(c, url, export(c, url))
    used = count(c, "ai_runs")
    assert used and delete(c, url).status_code == 303
    assert not exists(c, url) and "SC-TEST-001" not in c.get("/cases").text
    for table in FILLED:
        assert count(c, table) == 0, table
    assert not list((database.data_dir / "exports").glob("*.zip"))
    with database.connect() as con:
        case = dict(con.execute("SELECT * FROM cases").fetchone())
        run = con.execute("SELECT question, terms FROM ai_runs").fetchone()
        log = con.execute("SELECT actor, detail FROM audit WHERE action = 'case.deleted'").fetchone()
    assert "Sample" not in " ".join(map(str, case.values()))
    assert count(c, "ai_runs") == used and run["question"] == "" and run["terms"] == "", "monthly use still counts"
    assert log["actor"] == "examiner" and "SC-TEST-001" in log["detail"] and "Opened by mistake" in log["detail"]


def test_the_number_of_a_deleted_case_is_never_given_to_another(database):  # noqa: F811
    c, url, _ = setup(database)
    download(c, url, export(c, url))
    delete(c, url)
    from test_chats import ready
    assert ready(c) != url
