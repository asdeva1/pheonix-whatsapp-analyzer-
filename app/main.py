"""Phoenix: login, cases, consent record, audit log. Chat import is in chats.py."""
import hashlib
import hmac
import os
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import admin, ai, audit, chats, db, export, linked, package, removal, report, security, signup, triggers, usage, users, website
from . import engines, credits, excluded, reset
from .connector import Connector
from .cli import create_user
from .db import Database, SetupError
from .llm import Claude, Ollama

HERE = Path(__file__).parent
COOKIE = "__Host-phoenix"
MAX_UPLOAD = 4 * 1024 * 1024  # Vercel caps request bodies at 4.5 MB
LEGAL_BASES = ("Written consent", "Court order with holder present")
CONFIRMATIONS = {
    "present": "The account holder is present",
    "explained": "Purpose, scope and retention were explained in their language",
    "informed": "The holder knows how to remove a linked device",
    "signed": "The attached consent form is signed",
}
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}
# Changes whenever the style or script does, so browsers can keep them for a year.
ASSETS = hashlib.sha256(b"".join((HERE / "static" / n).read_bytes() for n in ("style.css", "app.js"))).hexdigest()[:10]


class NotSignedIn(Exception):
    pass


class MustChangePassword(Exception):
    pass


def create_first_user(database: Database) -> None:
    """Creates the first account from environment variables, only while there are no users."""
    name, password = os.environ.get("ADMIN_USERNAME"), os.environ.get("ADMIN_PASSWORD")
    if not (name and password):
        return
    with database.connect() as con:
        if con.execute("SELECT id FROM users LIMIT 1").fetchone():
            return
    if len(password) < security.MIN_PASSWORD:
        raise SetupError(f"ADMIN_PASSWORD must be at least {security.MIN_PASSWORD} characters. "
                         "Change it, then redeploy.")
    create_user(database, name, password, actor="setup")


# Cases dashboard filters and the stage names shown there.
CASE_VIEWS = {"analysed": ("Analysed", lambda c: c["runs"]),
              "you": ("Needs you", lambda c: c["stage"][0] in ("Needs consent", "Consent recorded", "Review")),
              "ready": ("Report ready", lambda c: c["stage"][0] == "Reviewed")}
STAGE_NAMES = {"Consent recorded": "Waiting to link phone", "Ask": "Ready to ask", "Review": "Findings to review",
               "Reviewed": "Report ready"}


def setup_app(message: str) -> FastAPI:
    """Serves only the reason the app cannot start."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    def explain(path: str):
        return PlainTextResponse(f"Phoenix is not set up yet. {message}", 503, headers=HEADERS)

    return app


def create_app(database: Database | None = None, connector=None, llm=None, launch=None,
               desktop=False, claude=None, writer=None) -> FastAPI:
    """desktop: one PC, local address only, first account created in the browser."""
    database = database or Database.from_env()
    connector = connector or Connector.from_env()
    llm = llm or Ollama.from_env()
    writer = writer or claude or Claude.writer_from_env()
    claude = claude or Claude.from_env()
    database.init()
    create_first_user(database)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    pages = Jinja2Templates(directory=HERE / "templates")

    pages.env.filters.update(engine=engines.label, plain=engines.clean, engine_key=engines.key, shown=engines.shown)
    pages.env.globals.update(highlight=triggers.highlight, matches=triggers.matches, assets=ASSETS)
    alerts: dict = {}   # flagged-message count per case, recounted only when its messages or triggers change

    def alert_count(con, case_id) -> int:
        rules = triggers.for_case(con, case_id)
        size = con.execute("SELECT COUNT(*) AS n FROM messages WHERE case_id = ?", (case_id,)).fetchone()["n"]
        key = (size, str(rules), str(sorted(excluded.ids(con, case_id))))
        if alerts.get(case_id, (None, 0))[0] != key:
            rows = con.execute(f"SELECT body, kind FROM messages WHERE case_id = ? AND {excluded.KEPT}", (case_id,)).fetchall()
            alerts[case_id] = (key, sum(bool(triggers.matches(r["body"], r["kind"], rules)) for r in rows))
        return alerts[case_id][1]

    def render(request, name, user=None, status=200, **ctx):
        return pages.TemplateResponse(request, name, {"user": user, **ctx}, status_code=status)

    def conn():
        with database.connect() as con:
            yield con

    def current_user(request: Request):
        with database.connect() as con:
            session = security.load_session(con, request.cookies.get(COOKIE))
            if session:
                session = dict(session) | {"balance": None}
                if session["platform"]:   # for the badges in the menu
                    session |= {"signups": signup.waiting_to_verify(con), "resets": reset.waiting(con)}
                elif not request.url.path.endswith("/progress") and credits.charged(con, session["org_id"]):
                    session["balance"] = credits.balance(con, session["org_id"])
        if not session:
            raise NotSignedIn
        if session["must_change"] and request.url.path not in ("/account", "/account/password", "/logout"):
            raise MustChangePassword
        return session

    def check_csrf(user, sent: str):
        if not hmac.compare_digest(user["csrf"].encode(), sent.encode()):
            raise HTTPException(403, "Form expired. Reload the page.")

    def admin_user(user=Depends(current_user)):
        if user["role"] != "admin":
            raise HTTPException(403, "Only an admin can do this")
        return user

    def owner_user(user=Depends(admin_user)):
        """The company that runs the service. Manages agencies; sees none of their cases."""
        if not user["platform"]:
            raise HTTPException(403, "Only the service owner can do this")
        return user

    @app.middleware("http")
    async def guard(request: Request, call_next):
        response = None
        if desktop and request.url.hostname not in ("127.0.0.1", "localhost"):
            response = PlainTextResponse("Phoenix answers only on this computer", 400)
        elif request.method == "POST":
            origin = request.headers.get("origin")
            length = request.headers.get("content-length", "")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                response = PlainTextResponse("Cross-site request refused", 403)
            elif not length.isdigit() or int(length) > MAX_UPLOAD + 64 * 1024:
                response = PlainTextResponse("Request too large or length missing", 413)
        response = response or await call_next(request)
        response.headers.update(HEADERS)
        path = request.url.path
        if path.startswith("/static/") and response.status_code in (200, 304):   # no case data in these
            keep = "v" in request.query_params or path.startswith("/static/fonts/")
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if keep else "no-cache"
        return response

    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.exception_handler(NotSignedIn)
    async def to_login(request, exc):
        return RedirectResponse("/login", 303)

    def has_users(con) -> bool:
        return bool(con.execute("SELECT id FROM users LIMIT 1").fetchone())

    @app.exception_handler(MustChangePassword)
    async def to_account(request, exc):
        return RedirectResponse("/account", 303)

    @app.get("/login")
    def login_form(request: Request):
        if desktop:
            with database.connect() as con:
                if not has_users(con):
                    return RedirectResponse("/setup", 303)
        return render(request, "login.html")

    def first_run(con=Depends(conn, scope="function")):
        if not desktop or has_users(con):
            raise HTTPException(404)

    @app.get("/setup", dependencies=[Depends(first_run)])
    def setup_form(request: Request):
        return render(request, "setup.html", minimum=security.MIN_PASSWORD)

    @app.post("/setup", dependencies=[Depends(first_run)])
    def setup_account(request: Request, username: str = Form(), password: str = Form(), repeat: str = Form()):
        name, error = username.strip(), None
        if not 0 < len(name) <= 64:
            error = "Choose a username of 1 to 64 characters."
        elif len(password) < security.MIN_PASSWORD:
            error = f"The password needs at least {security.MIN_PASSWORD} characters."
        elif password != repeat:
            error = "The two passwords do not match."
        if error:
            return render(request, "setup.html", status=400, error=error, minimum=security.MIN_PASSWORD)
        create_user(database, name, password, actor="setup")
        return RedirectResponse("/login", 303)

    @app.post("/login")
    def login(request: Request, username: str = Form(), password: str = Form(), remember: str = Form(""),
              con=Depends(conn, scope="function")):
        db.lock(con)  # count concurrent guesses one at a time
        user = con.execute("SELECT u.*, o.active AS org_active FROM users u JOIN organisations o "
                           "ON o.id = u.org_id WHERE username = ? OR (u.email <> '' AND u.email = ?) "
                           "ORDER BY CASE WHEN username = ? THEN 0 ELSE 1 END LIMIT 1",
                           (username, username.strip().lower(), username)).fetchone()
        locked = bool(user) and (user["locked_until"] > time.time() or not user["active"]
                                 or not user["org_active"])
        good = security.check_password(password, user["pw_hash"] if user else security.DUMMY_HASH)
        if not user and signup.pending(con, username, password):   # right password, not yet verified
            return render(request, "waiting.html")
        if not user or locked or not good:
            if user and not locked:
                failed = user["failed"] + 1
                until = time.time() + security.LOCK_SECONDS if failed >= security.MAX_FAILURES else 0
                con.execute("UPDATE users SET failed = ?, locked_until = ? WHERE id = ?",
                            (0 if until else failed, until, user["id"]))
            audit.record(con, username[:signup.MAX_EMAIL], "login.failed")
            return render(request, "login.html", status=401,
                          error="Sign-in failed. After 5 wrong tries the account locks for 15 minutes.")
        con.execute("UPDATE users SET failed = 0, locked_until = 0 WHERE id = ?", (user["id"],))
        reset.close(con, user["id"])   # they remembered it
        audit.record(con, user["username"], "login.ok")
        return signed_in(con, user["id"], remember == "yes")

    def signed_in(con, user_id, remember=False):
        token = security.create_session(con, user_id, remember)
        response = RedirectResponse("/", 303)
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", path="/",
                            max_age=security.REMEMBER_SECONDS if remember else None)
        return response

    @app.post("/logout")
    def logout(csrf: str = Form(), user=Depends(current_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        con.execute("DELETE FROM sessions WHERE token_hash = ?", (user["token_hash"],))
        audit.record(con, user["username"], "logout")
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict", path="/")
        return response

    def case_list(con, user) -> list:
        """The cases this person may see, each with where it stands. A fixed number of queries."""
        rows = con.execute(
            "SELECT c.*, k.legal_basis FROM cases c LEFT JOIN consents k ON k.case_id = c.id "
            "WHERE c.org_id = ? AND (? = 'admin' OR c.created_by = ? OR EXISTS (SELECT 1 FROM case_members m "
            "WHERE m.case_id = c.id AND m.user_id = ?)) ORDER BY c.id DESC",
            (user["org_id"], user["role"], user["username"], user["user_id"])).fetchall()

        def per_case(sql) -> dict:
            return {r["case_id"]: r["n"] for r in con.execute(sql).fetchall()}

        messages = per_case("SELECT case_id, COUNT(*) AS n FROM messages GROUP BY case_id")
        runs = per_case("SELECT case_id, COUNT(*) AS n FROM ai_runs GROUP BY case_id")
        active = per_case("SELECT case_id, COUNT(*) AS n FROM ai_runs WHERE status IN ('running', 'queued') "
                          "GROUP BY case_id")
        chats = per_case("SELECT case_id, COUNT(*) AS n FROM imports GROUP BY case_id")
        left_out = per_case("SELECT case_id, COUNT(*) AS n FROM chat_exclusions GROUP BY case_id")
        review = per_case("SELECT r.case_id, COUNT(*) AS n FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id "
                          "WHERE f.verdict = '' GROUP BY r.case_id")
        cases = []
        for row in rows:
            i = row["id"]
            if not row["legal_basis"]:
                stage = ("Needs consent", "", "Record consent", 5, "idle")
            elif not messages.get(i):
                stage = ("Consent recorded", "/link", "Link phone", 20, "idle")
            elif not runs.get(i):
                stage = ("Ask", "/ai", "Ask a question", 40, "go")
            elif active.get(i):
                stage = ("Analysing", "/ai", "Watch it", 60, "go")
            elif review.get(i):
                stage = ("Review", "/ai", "Open results", 80, "wait")
            else:
                stage = ("Reviewed", "/report", "Open report", 100, "go")
            cases.append(dict(row) | {"stage": stage, "stage_name": STAGE_NAMES.get(stage[0], stage[0]),
                                      "runs": runs.get(i, 0), "messages": messages.get(i, 0),
                                      "active": active.get(i, 0), "review": review.get(i, 0),
                                      "chats": chats.get(i, 0), "excluded": left_out.get(i, 0)})
        return cases

    @app.get("/")
    def home(request: Request):
        if not desktop and COOKIE not in request.cookies:   # a visitor, not an examiner whose session ended
            return render(request, "site.html", values={})
        user = current_user(request)
        with database.connect() as con:
            return dashboard(request, user, con)

    def dashboard(request, user, con):
        cases = case_list(con, user)
        pays = credits.charged(con, user["org_id"])
        limit = 0 if pays else usage.monthly_limit()
        done = usage.analyses(con, user["username"])
        stats = {"open": len(cases), "analysed": sum(bool(c["runs"]) for c in cases),
                 "review": sum(c["review"] for c in cases), "analyses": done, "limit": limit,
                 "left": max(0, limit - done) if limit else None}
        months = []
        if pays:
            stats["used"] = credits.used_this_month(con, user["org_id"])
            stats["balance"] = credits.balance(con, user["org_id"])
            used = credits.by_month(con, user["org_id"])
            top = max(n for _, n in used) or 1
            months = [{"name": date(int(m[:4]), int(m[5:]), 1).strftime("%b"), "used": n,
                       "x": 14 + i * 56, "h": max(2, round(n / top * 140))} for i, (m, n) in enumerate(used)]
        return render(request, "home.html", user, stats=stats, recent=cases[:5], months=months, pays=pays)

    @app.get("/cases")
    def cases_page(request: Request, q: str = "", show: str = "", user=Depends(current_user),
                   con=Depends(conn, scope="function")):
        cases = case_list(con, user)
        for c in cases:
            c["alerts"] = alert_count(con, c["id"]) if c["messages"] else 0
        show = show if show in CASE_VIEWS else ""
        tabs = [(key, name, sum(bool(wanted(c)) for c in cases)) for key, (name, wanted) in CASE_VIEWS.items()]
        q = q.strip()
        found = [c for c in cases if q.lower() in f"{c['case_ref']} {c['matter']} {c['holder_name']}".lower()
                 and (not show or CASE_VIEWS[show][1](c))]
        return render(request, "cases.html", user, cases=found, total=len(cases), tabs=tabs, q=q, show=show)

    @app.get("/analyses")
    def analyses_page(request: Request, user=Depends(current_user), con=Depends(conn, scope="function")):
        refs = {c["id"]: c["case_ref"] for c in case_list(con, user)}
        rows = con.execute(   # the same runs that usage.analyses counts
            "SELECT r.id, r.case_id, r.question, r.status, r.created_at, (SELECT COUNT(*) FROM ai_findings f "
            "WHERE f.run_id = r.id AND f.verdict = '') AS open, (SELECT COUNT(*) FROM ai_findings f "
            "WHERE f.run_id = r.id) AS found FROM ai_runs r WHERE r.created_by = ? AND r.created_at >= ? "
            "AND r.engine <> 'local' AND NOT (r.done = 0 AND r.status IN ('failed', 'interrupted', 'stopped')) "
            "ORDER BY r.id DESC", (user["username"], audit.now()[:7])).fetchall()
        rows = [dict(r) | {"ref": refs[r["case_id"]]} for r in rows if r["case_id"] in refs]
        limit = 0 if credits.charged(con, user["org_id"]) else usage.monthly_limit()
        return render(request, "analyses.html", user, rows=rows, used=usage.analyses(con, user["username"]),
                      limit=limit)

    @app.get("/cases/new")
    def new_case(request: Request, user=Depends(current_user)):
        with database.connect() as con:
            balance = credits.balance(con, user["org_id"]) if credits.charged(con, user["org_id"]) else None
        return render(request, "new_case.html", user, values={}, balance=balance, price=credits.CASE)

    @app.post("/cases")
    def create_case(request: Request, csrf: str = Form(), case_ref: str = Form(), matter: str = Form(),
                    organisation: str = Form(), holder_name: str = Form(), holder_number: str = Form(),
                    scope_chats: str = Form(), scope_from: date = Form(), scope_to: date = Form(),
                    user=Depends(current_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        values = {"case_ref": case_ref, "matter": matter, "organisation": organisation,
                  "holder_name": holder_name, "holder_number": holder_number,
                  "scope_chats": scope_chats}
        values = {k: v.strip() for k, v in values.items()}
        error = None
        if not all(values.values()) or any(len(v) > 500 for v in values.values()):
            error = "Fill in every field (500 characters at most)."
        elif not re.fullmatch(r"[A-Za-z0-9-]{3,40}", values["case_ref"]):
            error = "Case ID: 3 to 40 letters, digits or hyphens."
        elif scope_from > scope_to:
            error = "The date range ends before it starts."
        if not error:
            db.lock(con)
            if why := credits.short(con, user["org_id"], credits.CASE):
                return render(request, "new_case.html", user, 402, values=values, error=why, price=credits.CASE,
                              balance=credits.balance(con, user["org_id"]))
            values |= {"scope_from": scope_from.isoformat(), "scope_to": scope_to.isoformat(),
                       "created_by": user["username"], "created_at": audit.now(), "org_id": user["org_id"]}
            row = con.execute(
                f"INSERT INTO cases ({','.join(values)}) VALUES ({','.join('?' * len(values))}) "
                "ON CONFLICT DO NOTHING RETURNING id", list(values.values())).fetchone()
            if not row:
                error = "That case ID already exists."
            else:
                if not credits.charge(con, user["org_id"], credits.CASE, f"Case opened · {values['case_ref']}",
                                      f"case:{row['id']}", user["username"]):
                    raise HTTPException(409, "Not enough credits")
                audit.record(con, user["username"], "case.created", values["case_ref"])
                return RedirectResponse(f"/cases/{row['id']}", 303)
        return render(request, "new_case.html", user, 400, values=values, error=error, price=credits.CASE,
                      balance=credits.balance(con, user["org_id"]) if credits.charged(con, user["org_id"]) else None)

    def load_case(con, case_id: int, user):
        """Every case page comes through here. A case the user may not see looks like no case."""
        case = con.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if case and case["org_id"] != user["org_id"]:
            case = None
        if case and user["role"] != "admin" and case["created_by"] != user["username"]:
            member = con.execute("SELECT 1 AS x FROM case_members WHERE case_id = ? AND user_id = ?",
                                 (case_id, user["user_id"])).fetchone()
            case = case if member else None
        if not case:
            raise HTTPException(404, "No such case")
        consent = con.execute("SELECT legal_basis, witness, file_sha256, recorded_by, recorded_at FROM consents WHERE case_id = ?", (case_id,)).fetchone()
        return case, consent

    def case_page(request, user, con, case, consent, status=200, error=None):
        members, others = [], []
        if user["role"] == "admin":
            for row in con.execute(
                    "SELECT u.username, m.case_id FROM users u LEFT JOIN case_members m "
                    "ON m.user_id = u.id AND m.case_id = ? WHERE u.role = 'examiner' AND u.active = 1 "
                    "AND u.org_id = ? ORDER BY u.username", (case["id"], case["org_id"])).fetchall():
                (members if row["case_id"] else others).append(row["username"])
        have = con.execute(
            "SELECT (SELECT COUNT(*) FROM messages WHERE case_id = ?) AS messages, "
            "(SELECT COUNT(*) FROM ai_runs WHERE case_id = ?) AS runs, "
            "(SELECT COUNT(*) FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id WHERE r.case_id = ?) AS findings, "
            "(SELECT COUNT(*) FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id WHERE r.case_id = ? "
            "AND f.verdict = '') AS open", [case["id"]] * 4).fetchone()
        done = [bool(consent), bool(have["messages"]), bool(have["runs"]),
                bool(have["findings"]) and not have["open"], False]
        at = f"/cases/{case['id']}"
        names = [("Consent", "Signed and recorded", "case", at), ("Link phone", "Scan the QR code", "link", at + "/link"),
                 ("Ask", "Search the chats", "ask", at + "/ai"), ("Review", "Confirm findings", "review", at + "/review"),
                 ("Report", "Save as PDF", "report", at + "/report")]
        next_up = done.index(False)
        tiles = [{"name": n, "text": t, "icon": i, "href": h if consent else at,
                  "state": "Done" if done[k] else ("Next" if k == next_up else "Waiting")}
                 for k, (n, t, i, h) in enumerate(names)]
        return render(request, "case.html", user, status, case=case, consent=consent, error=error, tiles=tiles,
                      cloud=ai.cloud_record(con, case["id"]), can_cloud=bool(claude) and ai.cloud_enabled(con),
                      bases=LEGAL_BASES, confirmations=CONFIRMATIONS, members=members, others=others,
                      can_code=not removal.own(case, user) and removal.may_give_code(con, case, user["user_id"], user["role"]))

    @app.get("/cases/{case_id}")
    def show_case(request: Request, case_id: int, user=Depends(current_user), con=Depends(conn, scope="function")):
        case, consent = load_case(con, case_id, user)
        audit.record(con, user["username"], "case.viewed", case["case_ref"])
        return case_page(request, user, con, case, consent)

    def allow_cloud(con, user, case):
        con.execute("INSERT INTO cloud_consents (case_id, recorded_by, recorded_at) VALUES (?,?,?) "
                    "ON CONFLICT DO NOTHING", (case["id"], user["username"], audit.now()))
        audit.record(con, user["username"], "cloud_ai.allowed", case["case_ref"])

    @app.post("/cases/{case_id}/consent")
    def record_consent(request: Request, case_id: int, form_file: UploadFile,
                       csrf: str = Form(), legal_basis: str = Form(), witness: str = Form(),
                       confirm: list[str] = Form(default=[]), cloud: str = Form(""),
                       user=Depends(current_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        case, consent = load_case(con, case_id, user)
        if consent:
            raise HTTPException(409, "Consent is already recorded and cannot be replaced")
        content = form_file.file.read(MAX_UPLOAD + 1)
        error = None
        if legal_basis not in LEGAL_BASES:
            error = "Choose a legal basis."
        elif set(confirm) != set(CONFIRMATIONS):
            error = "Every confirmation is required."
        elif not witness.strip() or len(witness) > 200:
            error = "Name the witness."
        elif not content.startswith(b"%PDF-") or len(content) > MAX_UPLOAD:
            error = "Attach the signed form as a PDF of 4 MB or less."
        if error:
            return case_page(request, user, con, case, None, 400, error)
        digest = hashlib.sha256(content).hexdigest()
        added = con.execute(
            "INSERT INTO consents (case_id, legal_basis, witness, file_data, file_sha256, recorded_by, "
            "recorded_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING case_id",
            (case_id, legal_basis, witness.strip(), content, digest, user["username"],
             audit.now())).fetchone()
        if not added:
            raise HTTPException(409, "Consent is already recorded and cannot be replaced")
        audit.record(con, user["username"], "consent.recorded", f"{case['case_ref']} sha256={digest}")
        if cloud == "yes" and claude and ai.cloud_enabled(con):
            allow_cloud(con, user, case)
        return RedirectResponse(f"/cases/{case_id}", 303)

    @app.post("/cases/{case_id}/cloud")
    def cloud_consent(request: Request, case_id: int, csrf: str = Form(), confirm: str = Form(""), withdraw: str = Form(""),
                      user=Depends(current_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        case, consent = load_case(con, case_id, user)
        if not consent:
            raise HTTPException(409, "Record consent first")
        if withdraw:
            con.execute("DELETE FROM cloud_consents WHERE case_id = ?", (case_id,))
            audit.record(con, user["username"], "cloud_ai.withdrawn", case["case_ref"])
        elif confirm != "yes":
            return case_page(request, user, con, case, consent, 400,
                             "Confirm that the signed consent covers sending content to Anthropic.")
        else:
            allow_cloud(con, user, case)
        return RedirectResponse(f"/cases/{case_id}", 303)

    @app.post("/cases/{case_id}/members")
    def assign(case_id: int, csrf: str = Form(), username: str = Form(), remove: str = Form(""),
               user=Depends(admin_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        member = con.execute("SELECT id FROM users WHERE username = ? AND role = 'examiner' AND org_id = ?",
                             (username, user["org_id"])).fetchone()
        if not member:
            raise HTTPException(404, "No such examiner")
        if remove:
            con.execute("DELETE FROM case_members WHERE case_id = ? AND user_id = ?", (case_id, member["id"]))
        else:
            con.execute("INSERT INTO case_members VALUES (?,?) ON CONFLICT DO NOTHING", (case_id, member["id"]))
        audit.record(con, user["username"], "case.unassigned" if remove else "case.assigned",
                     f"{case['case_ref']} {username}")
        return RedirectResponse(f"/cases/{case_id}", 303)

    @app.get("/audit")
    def audit_page(request: Request, user=Depends(admin_user), con=Depends(conn, scope="function")):
        # the chain is one for the whole server; each agency reads only what its own people did
        rows = con.execute("SELECT * FROM audit WHERE actor IN (SELECT username FROM users WHERE org_id = ?) "
                           "OR (? = 1 AND actor IN ('setup', 'cli', 'signup')) ORDER BY seq DESC LIMIT 200",
                           (user["org_id"], user["org_id"])).fetchall()
        return render(request, "audit.html", user, rows=rows, intact=audit.verify(con))

    app.include_router(chats.router(conn=conn, current_user=current_user, check_csrf=check_csrf,
                                    load_case=load_case, render=render, max_upload=MAX_UPLOAD))
    app.include_router(reset.router(conn=conn, owner_user=owner_user, check_csrf=check_csrf, render=render,
                                    signed_in=signed_in))
    app.include_router(website.router(conn=conn, render=render))
    app.include_router(signup.router(conn=conn, owner_user=owner_user, check_csrf=check_csrf, render=render))
    app.include_router(excluded.router(conn=conn, current_user=current_user, check_csrf=check_csrf,
                                       load_case=load_case, render=render))
    app.include_router(credits.router(conn=conn, current_user=current_user, admin_user=admin_user,
                                      owner_user=owner_user, check_csrf=check_csrf, render=render))
    app.include_router(export.router(database=database, conn=conn, current_user=current_user, check_csrf=check_csrf,
                                     load_case=load_case, render=render, pages=pages))
    app.include_router(package.router(database=database, conn=conn, current_user=current_user, check_csrf=check_csrf,
                                      load_case=load_case, render=render, pages=pages))
    app.include_router(removal.router(database=database, conn=conn, current_user=current_user, admin_user=admin_user,
                                      check_csrf=check_csrf,
                                      load_case=load_case, render=render, connector=connector))
    app.include_router(linked.router(database=database, conn=conn, current_user=current_user,
                                     check_csrf=check_csrf, load_case=load_case, render=render,
                                     connector=connector, launch=launch or ai.in_background))
    app.include_router(users.router(database=database, conn=conn, current_user=current_user, admin_user=admin_user,
                                    check_csrf=check_csrf, render=render))
    app.include_router(admin.router(database=database, conn=conn, admin_user=admin_user, owner_user=owner_user,
                                    check_csrf=check_csrf, render=render))
    app.include_router(report.router(conn=conn, current_user=current_user, check_csrf=check_csrf,
                                     load_case=load_case, render=render, llm=llm,
                                     claude=claude, writer=writer))
    app.include_router(ai.router(database=database, conn=conn, current_user=current_user,
                                 check_csrf=check_csrf, load_case=load_case, render=render,
                                 llm=llm, claude=claude, writer=writer, launch=launch or ai.in_background))
    return app
