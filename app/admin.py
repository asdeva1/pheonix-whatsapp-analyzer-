"""The admin panel, the cloud analysis switch, and asking for a password reset."""
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import ai, audit, credits, db, security, signup, usage


def router(*, database, conn, admin_user, owner_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Admin = Depends(admin_user)
    Owner = Depends(owner_user)

    @routes.get("/forgot")
    def forgot_form(request: Request):
        return render(request, "forgot.html")

    @routes.post("/forgot")
    def forgot(request: Request, username: str = Form(), con=Db):
        # The reply is the same for any name. Only the first request is recorded, so it cannot flood the log.
        name = username.strip()[:signup.MAX_EMAIL]
        if con.execute("UPDATE users SET reset_requested = ? WHERE (username = ? OR (email <> '' AND email = ?)) "
                       "AND active = 1 AND reset_requested = '' RETURNING id", (audit.now(), name, name.lower())).fetchall():
            audit.record(con, name, "password.reset_requested")
        return render(request, "forgot.html", sent=True)

    @routes.get("/admin")
    def panel(request: Request, user=Admin, con=Db):
        people = [dict(r) for r in con.execute(
            "SELECT username, active, locked_until, reset_requested FROM users WHERE org_id = ? ORDER BY username",
            (user["org_id"],)).fetchall()]
        for p in people:
            p["analyses"] = usage.analyses(con, p["username"])
        return render(request, "admin.html", user, people=sorted(people, key=lambda p: -p["analyses"]),
                      requests=sorted((p for p in people if p["reset_requested"]),
                                      key=lambda p: p["reset_requested"]),
                      active=sum(p["active"] for p in people),
                      locked=sum(p["locked_until"] > time.time() for p in people),
                      total=sum(p["analyses"] for p in people), limit=usage.monthly_limit(),
                      cloud_on=ai.cloud_enabled(con))

    @routes.post("/admin/cloud")
    def switch(csrf: str = Form(), enabled: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        value = "on" if enabled == "yes" else "off"
        con.execute("INSERT INTO settings (name, value) VALUES ('cloud_ai', ?) "
                    "ON CONFLICT (name) DO UPDATE SET value = excluded.value", (value,))
        audit.record(con, user["username"], "cloud_ai.switched_" + value)
        return RedirectResponse("/admin", 303)

    def agencies(request, user, con, status=200, error=None):
        rows = [dict(r) for r in con.execute(
            "SELECT o.id, o.name, o.active, "
            "(SELECT COUNT(*) FROM users u WHERE u.org_id = o.id) AS people, "
            "(SELECT COUNT(*) FROM cases c WHERE c.org_id = o.id) AS cases, "
            "(SELECT COUNT(*) FROM ai_runs r JOIN cases c ON c.id = r.case_id WHERE c.org_id = o.id "
            "AND r.engine <> 'local' AND r.created_at >= ?) AS analyses "
            "FROM organisations o ORDER BY o.id", (audit.now()[:7],)).fetchall()]
        for r in rows:
            r["pays"] = credits.charged(con, r["id"])
            if r["pays"]:
                r["balance"] = credits.balance(con, r["id"])
                r["plan"] = con.execute("SELECT plan FROM organisations WHERE id = ?", (r["id"],)).fetchone()["plan"]
        wanted = con.execute("SELECT t.*, o.name FROM topup_requests t JOIN organisations o ON o.id = t.org_id "
                             "WHERE t.done_by = '' ORDER BY t.id").fetchall()
        demos = con.execute("SELECT * FROM demo_requests ORDER BY id DESC LIMIT 100").fetchall()
        return render(request, "platform.html", user, status, rows=rows, demos=demos, error=error, wanted=wanted, plans=credits.PLANS,
                      minimum=security.MIN_PASSWORD)

    @routes.get("/platform")
    def platform(request: Request, user=Owner, con=Db):
        return agencies(request, user, con)

    @routes.post("/platform")
    def add_agency(request: Request, csrf: str = Form(), name: str = Form(""), username: str = Form(""),
                   full_name: str = Form(""), password: str = Form(""), user=Owner, con=Db):
        check_csrf(user, csrf)
        agency, admin, error = " ".join(name.split()), username.strip(), None
        db.lock(con)
        if not 0 < len(agency) <= 200:
            error = "Name the agency (200 characters at most)."
        elif con.execute("SELECT id FROM organisations WHERE LOWER(name) = ?", (agency.lower(),)).fetchone():
            error = "That agency already exists."
        elif not 0 < len(admin) <= 64 or "/" in admin or len(full_name) > 200:
            error = "Username: 1 to 64 characters, without /."
        elif signup.taken(con, admin):
            error = "That username already exists."
        elif len(password) < security.MIN_PASSWORD:
            error = f"The password needs at least {security.MIN_PASSWORD} characters."
        if error:
            return agencies(request, user, con, 400, error)
        org = con.execute("INSERT INTO organisations (name, created_at) VALUES (?,?) RETURNING id",
                          (agency, audit.now())).fetchall()[0]["id"]
        con.execute("INSERT INTO users (username, pw_hash, role, full_name, must_change, org_id) "
                    "VALUES (?,?,'admin',?,1,?)", (admin, security.hash_password(password), full_name.strip(), org))
        audit.record(con, user["username"], "agency.created", f"{agency} admin={admin}")
        return RedirectResponse("/platform", 303)

    @routes.post("/platform/demo/{request_id}")
    def contacted(request_id: int, csrf: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        if not con.execute("UPDATE demo_requests SET handled_by = ? WHERE id = ? RETURNING id",
                           (user["username"], request_id)).fetchall():
            raise HTTPException(404, "No such request")
        audit.record(con, user["username"], "demo.contacted", str(request_id))
        return RedirectResponse("/platform", 303)

    @routes.post("/platform/{org_id}/active")
    def set_agency(request: Request, org_id: int, csrf: str = Form(), active: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        row = con.execute("SELECT name FROM organisations WHERE id = ?", (org_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such agency")
        if org_id == user["org_id"]:
            return agencies(request, user, con, 400, "You cannot suspend your own organisation.")
        on = active == "yes"
        con.execute("UPDATE organisations SET active = ? WHERE id = ?", (int(on), org_id))
        if not on:
            con.execute("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE org_id = ?)", (org_id,))
        audit.record(con, user["username"], "agency.enabled" if on else "agency.suspended", row["name"])
        return RedirectResponse("/platform", 303)

    return routes
