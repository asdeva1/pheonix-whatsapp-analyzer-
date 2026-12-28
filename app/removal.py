"""Deleting a case, by the agency's own admin.

An admin deletes a case they opened themselves after confirming it. A case opened by someone else needs a
downloaded export and a code made by a user on the case, so that two people agree. Where the admin is the only
one left on it, they make the code themselves. A code works once, for 15 minutes, and is cancelled after five wrong tries.

Everything collected for the case is removed. A blank row stays in `cases`, so that its number inside the
database is never handed to another case, and the analysis rows stay without their text, so that deleting
a case does not give back the month's analyses. The audit log records who deleted which case, when and why.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db, excluded
from .connector import ConnectorError

# Children before parents: the tables refer to one another.
BY_RUN = ("ai_findings", "ai_reports")
BY_CASE = ("media", "exports", "chat_exclusions", "messages", "imports", "consents", "copy_jobs", "exclusions",
           "case_triggers", "cloud_consents", "case_members", "case_exports",
           "delete_codes")
CODE_SECONDS = 15 * 60
CODE_TRIES = 5


def case_users(con, case) -> set:
    """Active users of the agency who opened the case or are assigned to it."""
    return {r["id"] for r in con.execute(
        "SELECT id FROM users WHERE active = 1 AND org_id = ? AND (username = ? OR id IN "
        "(SELECT user_id FROM case_members WHERE case_id = ?))",
        (case["org_id"], case["created_by"], case["id"])).fetchall()}


def own(case, user) -> bool:
    return user["role"] == "admin" and case["created_by"] == user["username"]


def may_give_code(con, case, user_id, role) -> bool:
    holders = case_users(con, case)
    if role != "admin":
        return user_id in holders
    others = holders - {user_id}
    return not others   # an admin approves their own deletion only when there is nobody else to ask


def digest(case_id, code) -> str:
    return hashlib.sha256(f"{case_id}:{code}".encode()).hexdigest()


def router(*, database, conn, current_user, admin_user, check_csrf, load_case, render, connector) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Admin = Depends(admin_user)
    User = Depends(current_user)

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
                      left_out=number("chat_exclusions"), needs_export=not own(case, user) and needs_export(con, case["id"]),
                      own_case=own(case, user),
                      own_code=may_give_code(con, case, user["user_id"], user["role"]))

    def approver(con, case, admin, code):
        """The user whose code this is, or None. A wrong code counts against it."""
        row = con.execute("SELECT * FROM delete_codes WHERE case_id = ?", (case["id"],)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        giver = con.execute("SELECT id, username, role FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        allowed = giver and (may_give_code(con, case, giver["id"], giver["role"]) or
                             (giver["id"] != admin["user_id"] and giver["id"] in case_users(con, case)))
        if allowed and hmac.compare_digest(digest(case["id"], code), row["code_hash"]):
            return giver["username"]
        if row["tries"] + 1 >= CODE_TRIES:
            con.execute("DELETE FROM delete_codes WHERE case_id = ?", (case["id"],))
        else:
            con.execute("UPDATE delete_codes SET tries = tries + 1 WHERE case_id = ?", (case["id"],))
        audit.record(con, admin["username"], "case.delete_code_refused", case["case_ref"])
        return None

    @routes.post("/cases/{case_id}/delete-code")
    def make_code(request: Request, case_id: int, csrf: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        if not may_give_code(con, case, user["user_id"], user["role"]):
            raise HTTPException(403, "A user on this case makes the deletion code.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        con.execute("DELETE FROM delete_codes WHERE case_id = ?", (case_id,))
        con.execute("INSERT INTO delete_codes (case_id, user_id, code_hash, expires) VALUES (?,?,?,?)",
                    (case_id, user["user_id"], digest(case_id, code), time.time() + CODE_SECONDS))
        audit.record(con, user["username"], "case.delete_code_made", case["case_ref"])
        return render(request, "delete_code.html", user, case=case, code=f"{code[:3]} {code[3:]}",
                      seconds=CODE_SECONDS)

    @routes.post("/cases/{case_id}/delete-code/cancel")
    def cancel_code(case_id: int, csrf: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        load_case(con, case_id, user)
        con.execute("DELETE FROM delete_codes WHERE case_id = ? AND user_id = ?", (case_id, user["user_id"]))
        return RedirectResponse(f"/cases/{case_id}", 303)

    @routes.get("/cases/{case_id}/delete")
    def show(request: Request, case_id: int, user=Admin, con=Db):
        case, _ = load_case(con, case_id, user)
        return page(request, user, con, case)

    @routes.post("/cases/{case_id}/delete")
    def delete(request: Request, case_id: int, csrf: str = Form(), reason: str = Form(""), case_ref: str = Form(""),
               understood: str = Form(""), code: str = Form(""), user=Admin, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        if isinstance(con, sqlite3.Connection):
            con.execute("PRAGMA secure_delete = ON")   # overwrite the freed space, not only unlink it
        db.lock(con)
        reason = " ".join(reason.split())[:200]
        if not own(case, user) and needs_export(con, case_id):
            return page(request, user, con, case, 409, "Export the whole case and download it first.", reason)
        if why := busy(con, case_id):
            return page(request, user, con, case, 409, why, reason)
        if not reason or case_ref.strip() != case["case_ref"] or understood != "yes":
            return page(request, user, con, case, 400,
                        "Give a reason, type the case number exactly and tick the box.", reason)
        approved_by = user["username"] if own(case, user) else approver(con, case, user, "".join(code.split()))
        if not approved_by:
            return page(request, user, con, case, 400,
                        "The deletion code is wrong, used up or older than 15 minutes. Ask for a new one.", reason)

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
                     f"approved_by={approved_by} reason={reason}")
        con.commit()   # the records go first: a file left behind is harmless, a record without its file is not
        for name in stored:
            (database.data_dir / "exports" / name).unlink(missing_ok=True)
        return RedirectResponse("/cases", 303)

    return routes
