"""Deleting a case: the agency's admin only, after the export, leaving no case data behind. Synthetic data only."""
import re
import time

from fastapi.testclient import TestClient

from app.cli import create_user
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_flow import FakeClaude, MediaConnector, acquire, ask, make_app
from test_package import download, export

FILLED = ("messages", "imports", "media", "consents", "case_members", "case_exports", "exports", "exclusions",
          "copy_jobs", "case_triggers", "cloud_consents", "chat_exclusions", "ai_findings", "ai_reports", "delete_codes")


def setup(database, own=False, **kw):  # noqa: F811
    connector = MediaConnector()
    c = make_app(database, connector=connector, **kw)
    with database.connect() as con:
        con.execute("UPDATE users SET role = 'admin'")
    url = acquire(c, exclude="")
    if not own:   # opened by a colleague who has since left, so the admin is the only one to ask
        with database.connect() as con:
            con.execute("UPDATE cases SET created_by = 'colleague'")
    return c, url, connector


def make_code(c, url):
    got = c.post(url + "/delete-code", data={"csrf": csrf(c)})
    assert got.status_code == 200, got.text
    return re.search(r'class="code">(\d{3}) (\d{3})<', got.text).group(1, 2)


def delete(c, url, **over):
    if "code" not in over:
        got = c.post(url + "/delete-code", data={"csrf": csrf(c)})
        found = re.search(r'class="code">(\d{3}) (\d{3})<', got.text)
        over["code"] = "".join(found.groups()) if found else ""
    data = {"csrf": csrf(c), "reason": "Opened by mistake", "case_ref": "SC-TEST-001", "understood": "yes"} | over
    return c.post(url + "/delete", data=data, follow_redirects=False)


def exists(c, url):
    return c.get(url).status_code == 200


def test_the_case_page_offers_deleting_to_an_admin(database):  # noqa: F811
    c, url, _ = setup(database)
    assert "Delete this case" in c.get(url).text
    assert "Export the whole case and download it" in c.get(url + "/delete").text


def test_an_examiner_can_neither_see_nor_delete(database):  # noqa: F811
    c, url, _ = setup(database, own=True)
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


def second_user(c, database, role="examiner", assigned=True):  # noqa: F811
    create_user(database, "helper", PASSWORD, role=role)
    if assigned:
        with database.connect() as con:
            con.execute("INSERT INTO case_members (case_id, user_id) SELECT 1, id FROM users WHERE username = 'helper'")
    other = TestClient(c.app, base_url="https://testserver")
    other.database = database
    other.post("/login", data={"username": "helper", "password": PASSWORD})
    return other


def ready_to_delete(database):  # noqa: F811
    c, url, _ = setup(database)
    download(c, url, export(c, url))
    return c, url


def typed(c, url):
    return "".join(make_code(c, url))


def test_the_admin_needs_the_code_from_the_case_user(database):  # noqa: F811
    c, url = ready_to_delete(database)
    helper = second_user(c, database)
    assert c.post(url + "/delete-code", data={"csrf": csrf(c)}).status_code == 403, "no approving your own deletion"
    assert "Generate deletion code" not in c.get(url).text
    assert "Generate deletion code" in helper.get(url).text
    assert delete(c, url, code="").status_code == 400
    assert delete(c, url, code=typed(helper, url)).status_code == 303
    with database.connect() as con:
        log = con.execute("SELECT detail FROM audit WHERE action = 'case.deleted'").fetchone()["detail"]
    assert "approved_by=helper" in log


def test_an_admin_alone_on_a_case_makes_the_code_themselves(database):  # noqa: F811
    c, url = ready_to_delete(database)
    assert "Generate deletion code" in c.get(url).text
    assert delete(c, url, code=typed(c, url)).status_code == 303


def test_someone_not_on_the_case_gets_no_code(database):  # noqa: F811
    c, url = ready_to_delete(database)
    stranger = second_user(c, database, assigned=False)
    assert stranger.post(url + "/delete-code", data={"csrf": csrf(stranger)}).status_code == 404


def test_a_code_expires_after_15_minutes(database, monkeypatch):  # noqa: F811
    c, url = ready_to_delete(database)
    code = typed(c, url)
    later = time.time() + 15 * 60 + 1
    monkeypatch.setattr("app.removal.time.time", lambda: later)
    assert delete(c, url, code=code).status_code == 400 and exists(c, url)


def test_five_wrong_tries_cancel_the_code(database):  # noqa: F811
    c, url = ready_to_delete(database)
    code = typed(c, url)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert delete(c, url, code=wrong).status_code == 400
    assert delete(c, url, code=code).status_code == 400 and exists(c, url)


def test_a_new_or_cancelled_code_stops_the_old_one(database):  # noqa: F811
    c, url = ready_to_delete(database)
    first, second = typed(c, url), typed(c, url)
    if first != second:
        assert delete(c, url, code=first).status_code == 400
    c.post(url + "/delete-code/cancel", data={"csrf": csrf(c)})
    assert delete(c, url, code=second).status_code == 400 and exists(c, url)


def test_a_code_from_a_user_since_taken_off_the_case_is_refused(database):  # noqa: F811
    c, url = ready_to_delete(database)
    helper = second_user(c, database)
    code = typed(helper, url)
    with database.connect() as con:
        con.execute("DELETE FROM case_members")
    assert delete(c, url, code=code).status_code == 400 and exists(c, url)


def test_an_admin_deletes_their_own_case_without_an_export_or_code(database):  # noqa: F811
    c, url, _ = setup(database, own=True)
    page = c.get(url + "/delete").text
    assert 'name="code"' not in page and "Export first" not in page and "no copy" in page
    assert "Generate deletion code" not in c.get(url).text
    assert delete(c, url, code="").status_code == 303 and not exists(c, url)
    assert count(c, "messages") == 0


def test_an_admins_own_case_still_needs_the_confirmation(database):  # noqa: F811
    c, url, _ = setup(database, own=True)
    assert delete(c, url, code="", understood="").status_code == 400 and exists(c, url)
