"""The public website and requests for a demo. Nothing here touches case data."""
import re
import time

from fastapi import APIRouter, Depends, Form, Request

from . import audit, db

PER_HOUR = 30   # for the whole site, so a script cannot fill the database
LIMITS = {"name": 120, "designation": 120, "agency": 200, "email": 200, "phone": 30, "city": 120, "message": 2000}


def router(*, conn, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")

    def page(request, status=200, **ctx):
        return render(request, "site.html", status=status, **{"values": {}} | ctx)

    @routes.get("/demo")
    def demo_form(request: Request):
        return page(request)

    @routes.post("/demo")
    def ask_for_demo(request: Request, name: str = Form(""), designation: str = Form(""), agency: str = Form(""),
                     email: str = Form(""), phone: str = Form(""), city: str = Form(""), message: str = Form(""),
                     website: str = Form(""), con=Db):
        values = {"name": name, "designation": designation, "agency": agency, "email": email, "phone": phone,
                  "city": city, "message": message}
        values = {k: v.strip() for k, v in values.items()}
        if website:   # a field people never see; only scripts fill it in
            return page(request, sent=True)
        error = None
        if not all(values[k] for k in ("name", "agency", "email", "phone")):
            error = "Give your name, agency, official email and phone number."
        elif any(len(v) > LIMITS[k] for k, v in values.items()):
            error = "One of the answers is too long."
        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["email"]):
            error = "Check the email address."
        elif not 8 <= len(re.sub(r"\D", "", values["phone"])) <= 15:
            error = "Check the phone number."
        if error:
            return page(request, 400, error=error, values=values)
        db.lock(con)
        now = time.time()
        if con.execute("SELECT id FROM demo_requests WHERE LOWER(email) = ? AND created > ?",
                       (values["email"].lower(), now - 86400)).fetchone():
            return page(request, sent=True)
        if con.execute("SELECT COUNT(*) AS n FROM demo_requests WHERE created > ?",
                       (now - 3600,)).fetchone()["n"] >= PER_HOUR:
            return page(request, 429, error="Too many requests just now. Please try again in an hour.", values=values)
        con.execute(f"INSERT INTO demo_requests ({','.join(values)}, created, created_at) "
                    f"VALUES ({','.join('?' * len(values))},?,?)", (*values.values(), now, audit.now()))
        return page(request, sent=True)

    return routes
