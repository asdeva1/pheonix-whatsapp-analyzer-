"""User management for admins, and each user's own account page."""
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db, security, signup, usage
from .cli import create_user

ROLES = ("examiner", "admin")


def router(*, database, conn, current_user, admin_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    Admin = Depends(admin_user)

    def registration(con, user_id):
        return con.execute("SELECT first_name, last_name, designation, department, state, district, phone, email "
                           "FROM registrations WHERE user_id = ?", (user_id,)).fetchone()

    def users_page(request, user, con, status=200, error=None, q="", values=None):
        rows = [dict(r) for r in con.execute(
            "SELECT u.username, u.full_name, u.role, u.active, u.locked_until, u.reset_requested, "
            "COALESCE(g.designation, '') AS designation, COALESCE(g.district, '') AS district, "
            "COALESCE(g.phone, '') AS phone FROM users u LEFT JOIN registrations g ON g.user_id = u.id "
            "WHERE u.org_id = ? ORDER BY u.id", (user["org_id"],)).fetchall()]
        rows = [r for r in rows if q.lower() in " ".join(
            (r["username"], r["full_name"], r["designation"], r["district"], r["phone"])).lower()]
        if values is None:   # a new user is normally in the admin's own department
            agency = con.execute("SELECT name FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
            values = {"department": agency["name"] if agency else ""}
        for r in rows:
            r["analyses"] = usage.analyses(con, r["username"])
            r["sonnet"] = usage.sonnet_reports(con, r["username"])
            r["locked"] = r["locked_until"] > time.time()
        return render(request, "users.html", user, status, error=error, rows=rows, roles=ROLES,
                      minimum=security.MIN_PASSWORD, q=q, limit=usage.monthly_limit(),
                      values=values, states=signup.STATES)

    def account_page(request, user, status=200, error=None, message=None):
        with database.connect() as con:
            mine = registration(con, user["user_id"])
        return render(request, "account.html", user, status, error=error, message=message,
                      minimum=security.MIN_PASSWORD, mine=mine)

    @routes.get("/users")
    def users(request: Request, q: str = "", user=Admin, con=Db):
        return users_page(request, user, con, q=q.strip()[:100])

    @routes.post("/users")
    def add(request: Request, csrf: str = Form(), first_name: str = Form(""), last_name: str = Form(""),
            designation: str = Form(""), department: str = Form(""), state: str = Form(""),
            district: str = Form(""), phone: str = Form(""), email: str = Form(""), role: str = Form(""),
            password: str = Form(""), user=Admin):
        check_csrf(user, csrf)
        values, error = signup.details(dict(
            first_name=first_name, last_name=last_name, designation=designation, department=department,
            state=state, district=district, phone=phone, email=email))
        name = values["email"]
        if not error and role not in ROLES:
            error = "Choose a role."
        elif not error and len(password) < security.MIN_PASSWORD:
            error = f"The password needs at least {security.MIN_PASSWORD} characters."
        if not error:
            with database.connect() as con:
                if signup.taken(con, name):
                    error = "An account with this email already exists."
                elif signup.is_open(con, name):
                    error = "This email has a sign-up waiting for verification."
        if not error and not create_user(database, name, password, actor=user["username"], role=role,
                                         full_name=f"{values['first_name']} {values['last_name']}",
                                         must_change=True, org_id=user["org_id"]):
            error = "An account with this email already exists."
        with database.connect() as con:
            if error:
                return users_page(request, user, con, 400, error, values=values | {"role": role})
            db.lock(con)
            added = con.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()["id"]
            con.execute("UPDATE users SET email = ? WHERE id = ?", (name, added))
            con.execute(f"INSERT INTO registrations ({','.join(values)}, pw_hash, status, created, created_at, "
                        f"decided_by, decided_at, user_id) VALUES ({','.join('?' * len(values))},'','activated',?,?,?,?,?)",
                        (*values.values(), time.time(), audit.now(), user["username"], audit.now(), added))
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
                    "reset_requested = '', reset_note = '' WHERE id = ?",
                    (security.hash_password(password), row["id"]))
        con.execute("DELETE FROM reset_links WHERE user_id = ?", (row["id"],))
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
        if registration(con, user["user_id"]):
            raise HTTPException(403, "These details were verified. Ask Smartclues to change them.")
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
