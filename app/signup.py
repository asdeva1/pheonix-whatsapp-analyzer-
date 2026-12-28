"""Sign-up by the public, and the service owner's phone verification before an account exists.

No email is sent. The applicant chooses a password, which opens nothing until the owner has called,
ticked every check and activated the account.
"""
import re
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db, security

PER_HOUR = 20   # for the whole site, so a script cannot bury the real requests
MAX_EMAIL = 100
OPEN = ("waiting", "not_answered")
CHECKS = {"answered": "The applicant answered on the registered number",
          "confirmed": "Name, designation and department confirmed",
          "email": "Email read back and confirmed",
          "office": "Department confirmed on its published office number"}
ROLES = {"examiner": "Examiner", "admin": "Agency admin"}
FIELDS = {"first_name": ("First name", 80), "last_name": ("Last name", 80), "designation": ("Designation", 120),
          "department": ("Department", 200), "state": ("State", 60), "district": ("Zonal / District", 120),
          "phone": ("Contact number", 20), "email": ("Email", MAX_EMAIL)}
STATES = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
    "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep",
    "Puducherry")
SHOW = {"waiting": "Waiting", "not_answered": "Not answered", "activated": "Activated", "rejected": "Rejected",
        "all": "All"}


def mobile(text: str) -> str:
    """An Indian mobile number as +91 XXXXX XXXXX, or "" if it is not one."""
    digits = re.sub(r"\D", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        return ""
    return f"+91 {digits[:5]} {digits[5:]}"


def details(given: dict) -> tuple[dict, str | None]:
    """The person's details tidied up, and what is wrong with them, if anything."""
    values = {k: " ".join(given[k].split()) for k in FIELDS}
    values["email"] = values["email"].lower()
    number = mobile(values["phone"])
    missing = [FIELDS[k][0] for k, v in values.items() if not v]
    if missing:
        return values, "Fill in: " + ", ".join(missing) + "."
    if any(len(v) > FIELDS[k][1] for k, v in values.items()):
        return values, "One of the answers is too long."
    if values["state"] not in STATES:
        return values, "Choose your state."
    if not number:
        return values, "Give a 10-digit mobile number."
    if not re.fullmatch(r"[^@\s/\\]+@[^@\s/\\]+\.[^@\s/\\]+", values["email"]):
        return values, "Check the email address."
    return values | {"phone": number}, None


def is_open(con, email: str) -> bool:
    """Whether a sign-up with this email is still waiting to be verified."""
    return bool(con.execute("SELECT id FROM registrations WHERE email = ? AND status IN ('waiting', 'not_answered')",
                            (email,)).fetchone())


def taken(con, name: str) -> bool:
    """Whether an account already signs in with this name or email."""
    return bool(con.execute("SELECT id FROM users WHERE LOWER(username) = ? OR email = ?",
                            (name.lower(), name.lower())).fetchone())


def waiting_to_verify(con) -> int:
    return con.execute("SELECT COUNT(*) AS n FROM registrations WHERE status = 'waiting'").fetchone()["n"]


def pending(con, email: str, password: str):
    """The open request this email and password belong to. Wrong tries lock it, as for an account."""
    row = con.execute("SELECT * FROM registrations WHERE email = ? AND status IN ('waiting', 'not_answered')",
                      (email.strip().lower(),)).fetchone()
    if not row or row["locked_until"] > time.time():
        return None
    if security.check_password(password, row["pw_hash"]):
        con.execute("UPDATE registrations SET failed = 0 WHERE id = ?", (row["id"],))
        return row
    failed = row["failed"] + 1
    until = time.time() + security.LOCK_SECONDS if failed >= security.MAX_FAILURES else 0
    con.execute("UPDATE registrations SET failed = ?, locked_until = ? WHERE id = ?",
                (0 if until else failed, until, row["id"]))
    return None


def router(*, conn, owner_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    Owner = Depends(owner_user)

    def form(request, values, status=200, error=None):
        return render(request, "register.html", status=status, error=error, values=values, states=STATES,
                      minimum=security.MIN_PASSWORD)

    @routes.get("/register")
    def register_form(request: Request):
        return form(request, {})

    @routes.post("/register")
    def register(request: Request, first_name: str = Form(""), last_name: str = Form(""),
                 designation: str = Form(""), department: str = Form(""), state: str = Form(""),
                 district: str = Form(""), phone: str = Form(""), email: str = Form(""), password: str = Form(""),
                 repeat: str = Form(""), agree: str = Form(""), website: str = Form(""), con=Db):
        given = dict(first_name=first_name, last_name=last_name, designation=designation, department=department,
                     state=state, district=district, phone=phone, email=email)
        values, error = details(given)
        number = mobile(values["phone"])
        if website:   # a field people never see; only scripts fill it in
            return render(request, "waiting.html", ending=number[-4:])
        if not error and len(password) < security.MIN_PASSWORD:
            error = f"The password needs at least {security.MIN_PASSWORD} characters."
        elif not error and password != repeat:
            error = "The two passwords do not match."
        elif not error and agree != "yes":
            error = "Tick the box so that we may call to verify you."
        if error:
            return form(request, values, 400, error)
        hashed = security.hash_password(password)   # before the lock, and the same work for a repeat
        db.lock(con)
        now = time.time()
        # the reply never says whether an email is already known
        known = taken(con, values["email"]) or is_open(con, values["email"])
        if not known:
            if con.execute("SELECT COUNT(*) AS n FROM registrations WHERE created > ? AND pw_hash <> ''",
                           (now - 3600,)).fetchone()["n"] >= PER_HOUR:
                return form(request, values, 429, "Too many requests just now. Please try again in an hour.")
            con.execute(f"INSERT INTO registrations ({','.join(values)}, pw_hash, created, created_at) "
                        f"VALUES ({','.join('?' * len(values))},?,?,?)",
                        (*values.values(), hashed, now, audit.now()))
            audit.record(con, "signup", "signup.received", values["email"])
        return render(request, "waiting.html", ending=number[-4:])

    @routes.get("/platform/signups")
    def listing(request: Request, show: str = "waiting", q: str = "", user=Owner, con=Db):
        show = show if show in SHOW else "waiting"
        rows = con.execute("SELECT * FROM registrations ORDER BY id DESC").fetchall()
        counts = {key: sum(r["status"] == key for r in rows) for key in SHOW if key != "all"}
        q = q.strip()[:100]
        wanted = [r for r in rows if show == "all" or r["status"] == show]
        if q:
            wanted = [r for r in wanted if q.lower() in " ".join(
                (r["first_name"], r["last_name"], r["phone"], r["email"], r["department"])).lower()]
        return render(request, "signups.html", user, rows=wanted[:200], counts=counts, show=show, tabs=SHOW, q=q)

    def load(con, signup_id):
        row = con.execute("SELECT * FROM registrations WHERE id = ?", (signup_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such request")
        return row

    def one(request, user, con, row, status=200, error=None, ticked=(), notes=None):
        agencies = con.execute("SELECT id, name FROM organisations ORDER BY name").fetchall()
        same = next((a["id"] for a in agencies if a["name"].lower() == row["department"].lower()), None)
        return render(request, "signup.html", user, status, error=error, row=row, checks=CHECKS, ticked=ticked,
                      agencies=agencies, same=same, roles=ROLES, open=row["status"] in OPEN, tabs=SHOW,
                      notes=row["notes"] if notes is None else notes)

    @routes.get("/platform/signups/{signup_id}")
    def show_one(request: Request, signup_id: int, user=Owner, con=Db):
        return one(request, user, con, load(con, signup_id))

    @routes.post("/platform/signups/{signup_id}")
    def decide(request: Request, signup_id: int, csrf: str = Form(), action: str = Form(),
               checks: list[str] = Form([]), agency: str = Form("new"), role: str = Form("examiner"),
               notes: str = Form(""), reason: str = Form(""), user=Owner, con=Db):
        check_csrf(user, csrf)
        db.lock(con)
        row = load(con, signup_id)
        if row["status"] not in OPEN:
            raise HTTPException(409, "This request has already been decided.")
        notes, reason = notes.strip()[:2000], " ".join(reason.split())[:500]

        def refuse(message):
            return one(request, user, con, row, 400, message, checks, notes)

        def close(status, user_id=None):
            con.execute("UPDATE registrations SET status = ?, notes = ?, reason = ?, decided_by = ?, "
                        "decided_at = ?, user_id = ?, pw_hash = CASE WHEN ? = 'not_answered' THEN pw_hash "
                        "ELSE '' END WHERE id = ?",
                        (status, notes, reason, user["username"], audit.now(), user_id, status, signup_id))

        if action == "not_answered":
            close("not_answered")
            audit.record(con, user["username"], "signup.not_answered", row["email"])
        elif action == "reject":
            if not reason:
                return refuse("Say why you are rejecting it.")
            close("rejected")
            audit.record(con, user["username"], "signup.rejected", f"{row['email']} reason={reason}")
        elif action == "activate":
            if set(CHECKS) - set(checks):
                return refuse("Tick all four checks before activating.")
            if role not in ROLES:
                return refuse("Choose a role.")
            if taken(con, row["email"]):
                return refuse("An account with this email already exists. Reject this request.")
            if agency == "new":
                found = con.execute("SELECT id, name FROM organisations WHERE LOWER(name) = ?",
                                    (row["department"].lower(),)).fetchone()
                if not found:
                    found = con.execute("INSERT INTO organisations (name, created_at) VALUES (?,?) "
                                        "RETURNING id, name", (row["department"], audit.now())).fetchall()[0]
                    audit.record(con, user["username"], "agency.created", found["name"])
            else:
                found = con.execute("SELECT id, name FROM organisations WHERE CAST(id AS TEXT) = ?",
                                    (agency,)).fetchone()
                if not found:
                    return refuse("Choose an agency.")
            added = con.execute(
                "INSERT INTO users (username, email, pw_hash, role, full_name, org_id) VALUES (?,?,?,?,?,?) "
                "RETURNING id", (row["email"], row["email"], row["pw_hash"], role,
                                 f"{row['first_name']} {row['last_name']}", found["id"])).fetchall()[0]
            close("activated", added["id"])
            audit.record(con, user["username"], "signup.activated",
                         f"{row['email']} agency={found['name']} role={role}")
        else:
            raise HTTPException(400, "Unknown action")
        return RedirectResponse("/platform/signups", 303)

    return routes
