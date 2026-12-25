"""The admin panel, the cloud analysis switch, and asking for a password reset."""
import time

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from . import ai, audit, usage


def router(*, database, conn, admin_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Admin = Depends(admin_user)

    @routes.get("/forgot")
    def forgot_form(request: Request):
        return render(request, "forgot.html")

    @routes.post("/forgot")
    def forgot(request: Request, username: str = Form(), con=Db):
        # The reply is the same for any name. Only the first request is recorded, so it cannot flood the log.
        name = username.strip()[:64]
        if con.execute("UPDATE users SET reset_requested = ? WHERE username = ? AND active = 1 "
                       "AND reset_requested = '' RETURNING id", (audit.now(), name)).fetchall():
            audit.record(con, name, "password.reset_requested")
        return render(request, "forgot.html", sent=True)

    @routes.get("/admin")
    def panel(request: Request, user=Admin, con=Db):
        people = [dict(r) for r in con.execute(
            "SELECT username, active, locked_until, reset_requested FROM users ORDER BY username").fetchall()]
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
    def switch(csrf: str = Form(), enabled: str = Form(), user=Admin, con=Db):
        check_csrf(user, csrf)
        value = "on" if enabled == "yes" else "off"
        con.execute("INSERT INTO settings (name, value) VALUES ('cloud_ai', ?) "
                    "ON CONFLICT (name) DO UPDATE SET value = excluded.value", (value,))
        audit.record(con, user["username"], "cloud_ai.switched_" + value)
        return RedirectResponse("/admin", 303)

    return routes
