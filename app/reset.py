"""Forgot password. No email is sent by the server.

The person asks with their registered email and number. The service owner calls the registered number,
ticks every check and gets a link that works once, for half an hour, to send by hand.
"""
import hashlib
import secrets
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db, security, signup

LINK_MINUTES = 30
CHECKS = {"answered": "The user answered on the registered number",
          "confirmed": "Name, designation and department confirmed",
          "asked": "The user says they asked for this reset"}


def waiting(con) -> int:
    return con.execute("SELECT COUNT(*) AS n FROM users WHERE reset_requested <> '' AND reset_note = '' "
                       "AND platform = 0").fetchone()["n"]


def close(con, user_id) -> None:
    """Ends any request and any unused link for this account."""
    con.execute("UPDATE users SET reset_requested = '', reset_note = '' WHERE id = ?", (user_id,))
    con.execute("DELETE FROM reset_links WHERE user_id = ?", (user_id,))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def router(*, conn, owner_user, check_csrf, render, signed_in) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Owner = Depends(owner_user)

    @routes.get("/forgot")
    def forgot_form(request: Request):
        return render(request, "forgot.html")

    @routes.post("/forgot")
    def forgot(request: Request, username: str = Form(), phone: str = Form(""), con=Db):
        # The reply is the same whatever was typed. Only the first request is recorded, so it cannot flood the log.
        name = username.strip()[:signup.MAX_EMAIL]
        row = con.execute("SELECT u.id, COALESCE(g.phone, '') AS phone FROM users u "
                          "LEFT JOIN registrations g ON g.user_id = u.id "
                          "WHERE (u.username = ? OR (u.email <> '' AND u.email = ?)) AND u.active = 1",
                          (name, name.lower())).fetchone()
        if row and (not row["phone"] or row["phone"] == signup.mobile(phone)):
            if con.execute("UPDATE users SET reset_requested = ?, reset_note = '' WHERE id = ? "
                           "AND reset_requested = '' RETURNING id", (audit.now(), row["id"])).fetchall():
                audit.record(con, name, "password.reset_requested")
        return render(request, "forgot.html", sent=True)

    def requests_page(request, user, con, status=200, error=None, made=None):
        rows = con.execute(
            "SELECT u.id, u.username, u.full_name, u.email, u.reset_requested, u.reset_note, o.name AS agency, "
            "COALESCE(g.phone, '') AS phone, COALESCE(g.designation, '') AS designation "
            "FROM users u JOIN organisations o ON o.id = u.org_id LEFT JOIN registrations g ON g.user_id = u.id "
            "WHERE u.reset_requested <> '' AND u.platform = 0 ORDER BY u.reset_requested").fetchall()
        return render(request, "resets.html", user, status, rows=rows, checks=CHECKS, error=error, made=made,
                      minutes=LINK_MINUTES)

    @routes.get("/platform/resets")
    def listing(request: Request, user=Owner, con=Db):
        return requests_page(request, user, con)

    @routes.post("/platform/resets/{user_id}")
    def decide(request: Request, user_id: int, csrf: str = Form(), action: str = Form(),
               checks: list[str] = Form([]), user=Owner, con=Db):
        check_csrf(user, csrf)
        db.lock(con)
        row = con.execute("SELECT username, email, reset_requested, platform FROM users WHERE id = ?",
                          (user_id,)).fetchone()
        if not row or not row["reset_requested"] or row["platform"]:
            raise HTTPException(409, "There is no open request for this account.")
        if action == "reject":
            close(con, user_id)
            audit.record(con, user["username"], "password.reset_rejected", row["username"])
        elif action == "not_answered":
            con.execute("UPDATE users SET reset_note = ? WHERE id = ?", (f"Not answered {audit.now()[:16]}", user_id))
            audit.record(con, user["username"], "password.reset_not_answered", row["username"])
        elif action == "link":
            if set(CHECKS) - set(checks):
                return requests_page(request, user, con, 400, "Tick all three checks before making a link.")
            token = secrets.token_urlsafe(32)
            con.execute("DELETE FROM reset_links WHERE user_id = ?", (user_id,))
            con.execute("INSERT INTO reset_links (user_id, token_hash, expires, made_by, made_at) VALUES (?,?,?,?,?)",
                        (user_id, digest(token), time.time() + LINK_MINUTES * 60, user["username"], audit.now()))
            con.execute("UPDATE users SET reset_note = ? WHERE id = ?", (f"Link made {audit.now()[:16]}", user_id))
            audit.record(con, user["username"], "password.reset_link_made", row["username"])
            # after the # so that the secret never reaches a server log
            link = f"https://{request.headers['host']}/reset#{token}"
            return requests_page(request, user, con, made={"link": link, "email": row["email"],
                                                          "name": row["username"]})
        else:
            raise HTTPException(400, "Unknown action")
        return RedirectResponse("/platform/resets", 303)

    def reset_page(request, token="", status=200, error=None):
        return render(request, "reset.html", status=status, token=token, error=error, minimum=security.MIN_PASSWORD)

    @routes.get("/reset")
    def reset_form(request: Request):
        return reset_page(request)

    @routes.post("/reset")
    def reset(request: Request, token: str = Form(""), password: str = Form(""), repeat: str = Form(""), con=Db):
        db.lock(con)   # a link works once, however many times it is pressed
        row = con.execute("SELECT l.user_id, l.expires, u.username, u.active, o.active AS org_active "
                          "FROM reset_links l JOIN users u ON u.id = l.user_id "
                          "JOIN organisations o ON o.id = u.org_id WHERE l.token_hash = ?",
                          (digest(token),)).fetchone()
        if not row or row["expires"] < time.time() or not row["active"] or not row["org_active"]:
            return reset_page(request, status=400, error="This link has ended. Request a new one.")
        if len(password) < security.MIN_PASSWORD or password != repeat:
            return reset_page(request, token, 400, f"The password needs at least {security.MIN_PASSWORD} "
                                                   "characters, typed the same twice.")
        con.execute("UPDATE users SET pw_hash = ?, must_change = 0, failed = 0, locked_until = 0 WHERE id = ?",
                    (security.hash_password(password), row["user_id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
        close(con, row["user_id"])
        audit.record(con, row["username"], "password.reset_by_link")
        return signed_in(con, row["user_id"])

    return routes
