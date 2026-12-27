"""User management for admins, and each user's own account page."""
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, security, usage
from .cli import create_user

ROLES = ("examiner", "admin")


def router(*, database, conn, current_user, admin_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    Admin = Depends(admin_user)

    def users_page(request, user, con, status=200, error=None, q=""):
        rows = [dict(r) for r in con.execute("SELECT username, full_name, role, active, locked_until, reset_requested "
                                             "FROM users WHERE org_id = ? ORDER BY id", (user["org_id"],)).fetchall()]
        rows = [r for r in rows if q.lower() in (r["username"] + " " + r["full_name"]).lower()]
        for r in rows:
            r["analyses"] = usage.analyses(con, r["username"])
            r["sonnet"] = usage.sonnet_reports(con, r["username"])
            r["locked"] = r["locked_until"] > time.time()
        return render(request, "users.html", user, status, error=error, rows=rows, roles=ROLES,
                      minimum=security.MIN_PASSWORD, q=q, limit=usage.monthly_limit())

    def account_page(request, user, status=200, error=None, message=None):
        return render(request, "account.html", user, status, error=error, message=message,
                      minimum=security.MIN_PASSWORD)

    @routes.get("/users")
    def users(request: Request, q: str = "", user=Admin, con=Db):
        return users_page(request, user, con, q=q.strip()[:100])

    @routes.post("/users")
    def add(request: Request, csrf: str = Form(), username: str = Form(), full_name: str = Form(""),
            role: str = Form(), password: str = Form(), user=Admin):
        check_csrf(user, csrf)
        name, error = username.strip(), None
        if not 0 < len(name) <= 64 or "/" in name or len(full_name) > 200:
            error = "Username: 1 to 64 characters, without /."
        elif role not in ROLES:
            error = "Choose a role."
        elif len(password) < security.MIN_PASSWORD:
            error = f"The password needs at least {security.MIN_PASSWORD} characters."
        elif not create_user(database, name, password, actor=user["username"], role=role,
                             full_name=full_name.strip(), must_change=True, org_id=user["org_id"]):
            error = "That username already exists."
        if error:
            with database.connect() as con:
                return users_page(request, user, con, 400, error)
        return RedirectResponse("/users", 303)

    def target(con, user, username):
        row = con.execute("SELECT id, role FROM users WHERE username = ? AND org_id = ?",
                          (username, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(404, "No such user")
        return row

    @routes.post("/users/{username}/active")
    def set_active(request: Request, username: str, csrf: str = Form(), active: str = Form(),
                   user=Admin, con=Db):
        check_csrf(user, csrf)
        row = target(con, user, username)
        if row["id"] == user["user_id"]:
            return users_page(request, user, con, 400, "You cannot disable your own account.")
        on = active == "yes"
        con.execute("UPDATE users SET active = ?, failed = 0, locked_until = 0 WHERE id = ?", (int(on), row["id"]))
        if not on:
            con.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        audit.record(con, user["username"], "user.enabled" if on else "user.disabled", username)
        return RedirectResponse("/users", 303)

    @routes.post("/users/{username}/password")
    def set_password(request: Request, username: str, csrf: str = Form(), password: str = Form(),
                     user=Admin, con=Db):
        check_csrf(user, csrf)
        row = target(con, user, username)
        if row["id"] == user["user_id"]:
            return users_page(request, user, con, 400, "Change your own password under My account.")
        if len(password) < security.MIN_PASSWORD:
            return users_page(request, user, con, 400, f"The password needs at least {security.MIN_PASSWORD} characters.")
        con.execute("UPDATE users SET pw_hash = ?, must_change = 1, failed = 0, locked_until = 0, "
                    "reset_requested = '' WHERE id = ?",
                    (security.hash_password(password), row["id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        audit.record(con, user["username"], "user.password_reset", username)
        return RedirectResponse("/users", 303)

    @routes.post("/users/{username}/unlock")
    def unlock(username: str, csrf: str = Form(), user=Admin, con=Db):
        check_csrf(user, csrf)
        row = target(con, user, username)
        con.execute("UPDATE users SET failed = 0, locked_until = 0 WHERE id = ?", (row["id"],))
        audit.record(con, user["username"], "user.unlocked", username)
        return RedirectResponse("/users", 303)

    @routes.get("/account")
    def account(request: Request, user=User):
        return account_page(request, user)

    @routes.post("/account/name")
    def set_name(csrf: str = Form(), full_name: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        con.execute("UPDATE users SET full_name = ? WHERE id = ?", (full_name.strip()[:200], user["user_id"]))
        audit.record(con, user["username"], "user.name_changed", full_name.strip()[:200])
        return RedirectResponse("/account", 303)

    @routes.post("/account/password")
    def change_password(request: Request, csrf: str = Form(), current: str = Form(), password: str = Form(),
                        repeat: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        row = con.execute("SELECT pw_hash FROM users WHERE id = ?", (user["user_id"],)).fetchone()
        error = None
        if not security.check_password(current, row["pw_hash"]):
            error = "The current password is wrong."
            audit.record(con, user["username"], "password.change_failed")
        elif len(password) < security.MIN_PASSWORD or password != repeat:
            error = f"The new password needs at least {security.MIN_PASSWORD} characters, typed the same twice."
        elif password == current:
            error = "Choose a password different from the current one."
        if error:
            return account_page(request, user, 400, error)
        con.execute("UPDATE users SET pw_hash = ?, must_change = 0 WHERE id = ?",
                    (security.hash_password(password), user["user_id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?",
                    (user["user_id"], user["token_hash"]))
        audit.record(con, user["username"], "password.changed")
        return RedirectResponse("/", 303)

    return routes
