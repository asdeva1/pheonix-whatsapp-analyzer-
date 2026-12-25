"""Linked-device acquisition: the account holder scans a QR code, chosen chats are copied, the device is removed."""
import hashlib
import json
import os
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from . import audit
from .chats import message_hash
from .connector import ConnectorError


def router(*, conn, current_user, check_csrf, load_case, render, connector) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    zone_name = os.environ.get("PHOENIX_TIMEZONE", "Asia/Kolkata")
    zone = ZoneInfo(zone_name)

    def bounds(case) -> tuple[int, int]:
        """The consented range as Unix seconds: first second of the first day to last of the last."""
        first = datetime.combine(date.fromisoformat(case["scope_from"]), time(), zone)
        after = datetime.combine(date.fromisoformat(case["scope_to"]) + timedelta(days=1), time(), zone)
        return int(first.timestamp()), int(after.timestamp()) - 1

    def page(request, user, case, consent, status=200, error=None, session=None, unlinked=True):
        return render(request, "link.html", user, status, case=case, consent=consent, error=error,
                      available=connector is not None, session=session, unlinked=unlinked,
                      zone=zone_name)

    def ready_case(con, case_id, user):
        case, consent = load_case(con, case_id, user)
        if not consent:
            raise HTTPException(409, "Record consent before linking a device")
        if not connector:
            raise HTTPException(409, "Device linking is not available on this server")
        return case, consent

    def end_session(con, user, case) -> bool:
        try:
            unlinked = connector.stop(case["id"])
        except ConnectorError:
            unlinked = False
        audit.record(con, user["username"], "link.unlinked" if unlinked else "link.unlink_failed",
                     case["case_ref"])
        return unlinked

    def back(case_id, unlinked=True):
        return RedirectResponse(f"/cases/{case_id}/link" + ("" if unlinked else "?unlinked=no"), 303)

    @routes.get("/cases/{case_id}/link")
    def show(request: Request, case_id: int, unlinked: str = "", user=User, con=Db):
        case, consent = load_case(con, case_id, user)
        session, error = None, None
        if connector and consent:
            try:
                session = connector.status(case_id)
            except ConnectorError as problem:
                error = str(problem)
        return page(request, user, case, consent, error=error, session=session,
                    unlinked=unlinked != "no")

    @routes.post("/cases/{case_id}/link")
    def start(request: Request, case_id: int, csrf: str = Form(), holder_scans: str = Form(""),
              user=User, con=Db):
        check_csrf(user, csrf)
        case, consent = ready_case(con, case_id, user)
        number = re.sub(r"\D", "", case["holder_number"]).lstrip("0")
        if holder_scans != "yes":
            return page(request, user, case, consent, 400, "Confirm the statement before linking.")
        if len(number) < 10:
            return page(request, user, case, consent, 400,
                        "The case needs the holder's full WhatsApp number to check who scans.")
        try:
            connector.start(case_id, *bounds(case), number)
        except ConnectorError as problem:
            return page(request, user, case, consent, 502, str(problem))
        audit.record(con, user["username"], "link.started", case["case_ref"])
        return back(case_id)

    @routes.get("/cases/{case_id}/link/qr.svg")
    def qr(case_id: int, user=User, con=Db):
        ready_case(con, case_id, user)
        try:
            image = connector.qr(case_id)
        except ConnectorError:
            image = None
        if not image:
            raise HTTPException(404, "No QR code now")
        return Response(image, media_type="image/svg+xml")

    @routes.post("/cases/{case_id}/link/collect")
    def collect(request: Request, case_id: int, csrf: str = Form(),
                chats: list[str] = Form(default=[]), in_scope: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        case, consent = ready_case(con, case_id, user)

        def refuse(message, status=400):
            try:
                session = connector.status(case_id)
            except ConnectorError:
                session = None
            return page(request, user, case, consent, status, message, session)

        if not chats or in_scope != "yes":
            return refuse("Choose the chats and confirm that they are inside the consented scope.")
        try:
            found = connector.collect(case_id, chats)
        except ConnectorError as problem:
            return refuse(str(problem), 502)

        since, until = bounds(case)
        stored = 0
        for chat in found:
            if chat["id"] not in chats:
                continue
            kept = [(datetime.fromtimestamp(m["ts"], zone).strftime("%Y-%m-%d %H:%M:%S"),
                     case["holder_name"] if m["from_me"] else m["sender"], m["body"], m["kind"])
                    for m in chat["messages"] if since <= m["ts"] <= until]
            if not kept:
                continue
            digest = hashlib.sha256(json.dumps([chat["id"], kept]).encode()).hexdigest()
            row = con.execute(
                "INSERT INTO imports (case_id, chat_name, file_name, file_sha256, date_order, "
                "found, kept, imported_by, imported_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT DO NOTHING RETURNING id",
                (case_id, chat["name"][:200], "linked device", digest, "linked", len(chat["messages"]),
                 len(kept), user["username"], audit.now())).fetchone()
            if not row:
                continue
            con.executemany(
                "INSERT INTO messages (import_id, case_id, seq, sent_at, sender, body, kind, sha256) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [(row["id"], case_id, n, sent_at, sender, body, kind,
                  message_hash(sent_at, sender, body))
                 for n, (sent_at, sender, body, kind) in enumerate(kept, 1)])
            audit.record(con, user["username"], "chat.acquired",
                         f"{case['case_ref']} kept={len(kept)} zone={zone_name} sha256={digest}")
            stored += len(kept)
        if not stored:
            return refuse("Nothing new was found in the chosen chats. The device is still linked.")
        con.commit()  # keep the evidence before unlinking
        if end_session(con, user, case):
            return RedirectResponse(f"/cases/{case_id}/messages", 303)
        return back(case_id, unlinked=False)

    @routes.post("/cases/{case_id}/link/cancel")
    def cancel(case_id: int, csrf: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = ready_case(con, case_id, user)
        return back(case_id, end_session(con, user, case))

    return routes
