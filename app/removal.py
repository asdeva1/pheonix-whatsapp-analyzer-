"""Deleting a case, by the agency's own admin.

Everything collected for the case is removed. A blank row stays in `cases`, so that its number inside the
database is never handed to another case, and the analysis rows stay without their text, so that deleting
a case does not give back the month's analyses. The audit log records who deleted which case, when and why.
"""
import json
import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db, excluded
from .connector import ConnectorError

# Children before parents: the tables refer to one another.
BY_RUN = ("ai_findings", "ai_reports")
BY_CASE = ("media", "exports", "chat_exclusions", "messages", "imports", "consents", "copy_jobs", "exclusions",
           "case_triggers", "cloud_consents", "case_members", "case_exports")


def router(*, database, conn, admin_user, check_csrf, load_case, render, connector) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Admin = Depends(admin_user)

    def needs_export(con, case_id) -> bool:
        """True while there are messages that no downloaded whole-case export holds."""
        chats = {r["import_id"] for r in con.execute(
            f"SELECT DISTINCT import_id FROM messages WHERE case_id = ? AND {excluded.KEPT}", (case_id,)).fetchall()}
        row = con.execute("SELECT chat_ids FROM case_exports WHERE case_id = ? AND downloaded_at <> '' "
                          "ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
        return bool(chats) and not (row and chats <= set(json.loads(row["chat_ids"])))

    def busy(con, case_id) -> str:
        if con.execute("SELECT 1 AS x FROM ai_runs WHERE case_id = ? AND status IN ('running', 'queued')",
                       (case_id,)).fetchone():
            return "An analysis of this case is waiting or running."
        try:
            if connector and connector.status(case_id):
                return "A phone is still linking or linked to this case. Unlink it first."
        except ConnectorError:
            return "The linking service did not answer, so the phone link could not be checked. Try again."
        return ""

    def page(request, user, con, case, status=200, error=None, reason=""):
        def number(table):
            return con.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE case_id = ?", (case["id"],)).fetchone()["n"]

        return render(request, "delete_case.html", user, status, error=error, case=case, reason=reason,
                      messages=number("messages"), files=number("media"), analyses=number("ai_runs"),
                      left_out=number("chat_exclusions"), needs_export=needs_export(con, case["id"]))

    @routes.get("/cases/{case_id}/delete")
    def show(request: Request, case_id: int, user=Admin, con=Db):
        case, _ = load_case(con, case_id, user)
        return page(request, user, con, case)

    @routes.post("/cases/{case_id}/delete")
    def delete(request: Request, case_id: int, csrf: str = Form(), reason: str = Form(""), case_ref: str = Form(""),
               understood: str = Form(""), user=Admin, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        if isinstance(con, sqlite3.Connection):
            con.execute("PRAGMA secure_delete = ON")   # overwrite the freed space, not only unlink it
        db.lock(con)
        reason = " ".join(reason.split())[:200]
        if needs_export(con, case_id):
            return page(request, user, con, case, 409, "Export the whole case and download it first.", reason)
        if why := busy(con, case_id):
            return page(request, user, con, case, 409, why, reason)
        if not reason or case_ref.strip() != case["case_ref"] or understood != "yes":
            return page(request, user, con, case, 400,
                        "Give a reason, type the case number exactly and tick the box.", reason)

        stored = [r["file_name"] for table in ("exports", "case_exports") for r in con.execute(
            f"SELECT file_name FROM {table} WHERE case_id = ?", (case_id,)).fetchall()]
        messages = con.execute("SELECT COUNT(*) AS n FROM messages WHERE case_id = ?", (case_id,)).fetchone()["n"]
        last = con.execute("SELECT sha256 FROM case_exports WHERE case_id = ? AND downloaded_at <> '' "
                           "ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
        for table in BY_RUN:
            con.execute(f"DELETE FROM {table} WHERE run_id IN (SELECT id FROM ai_runs WHERE case_id = ?)", (case_id,))
        con.execute("UPDATE ai_runs SET question = '', terms = '', error = '' WHERE case_id = ?", (case_id,))
        for table in BY_CASE:
            con.execute(f"DELETE FROM {table} WHERE case_id = ?", (case_id,))
        con.execute("UPDATE cases SET org_id = 0, case_ref = ?, matter = '', organisation = '', holder_name = '', "
                    "holder_number = '', scope_chats = '', scope_from = '', scope_to = '', created_by = '' "
                    "WHERE id = ?", (f"deleted-{case_id}", case_id))
        audit.record(con, user["username"], "case.deleted",
                     f"{case['case_ref']} messages={messages} export_sha256={last['sha256'] if last else 'none'} "
                     f"reason={reason}")
        con.commit()   # the records go first: a file left behind is harmless, a record without its file is not
        for name in stored:
            (database.data_dir / "exports" / name).unlink(missing_ok=True)
        return RedirectResponse("/cases", 303)

    return routes
