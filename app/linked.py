"""Linked-device acquisition: the account holder scans a QR code, chosen chats are copied, the device is removed."""
import hashlib
import json
import os
import re
import threading
import time as clock
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from . import audit
from .chats import message_hash
from .connector import ConnectorError


MAX_CASE_MEDIA = 5 * 1024 * 1024 * 1024
WORKERS = 4        # files downloaded at the same time
CHECK_EVERY = 3    # seconds between checks that the link is still alive


def router(*, database, conn, current_user, check_csrf, load_case, render, connector, launch) -> APIRouter:
    routes = APIRouter()
    active = set()   # cases being copied by this process; a job from before a restart is not in it
    guard = threading.Lock()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    zone_name = os.environ.get("PHOENIX_TIMEZONE", "Asia/Kolkata")
    zone = ZoneInfo(zone_name)

    def bounds(case) -> tuple[int, int]:
        """The consented range as Unix seconds: first second of the first day to last of the last."""
        first = datetime.combine(date.fromisoformat(case["scope_from"]), time(), zone)
        after = datetime.combine(date.fromisoformat(case["scope_to"]) + timedelta(days=1), time(), zone)
        return int(first.timestamp()), int(after.timestamp()) - 1

    def excluded_names(con, case_id) -> str:
        row = con.execute("SELECT names FROM exclusions WHERE case_id = ?", (case_id,)).fetchone()
        return row["names"] if row else ""

    def is_excluded(names: str, chat_id: str, name: str) -> bool:
        for term in (t.strip().lower() for t in re.split(r"[,\n]", names)):
            digits = re.sub(r"\D", "", term)
            if term and (term in name.lower() or (len(digits) >= 8 and digits in chat_id)):
                return True
        return False

    def page(request, user, case, consent, status=200, error=None, session=None, unlinked=True, names=""):
        if session and session.get("chats"):
            session = session | {"chats": [c | {"excluded": is_excluded(names, c["id"], c["name"])}
                                           for c in session["chats"]]}
        with database.connect() as con:
            progress = progress_of(con, case["id"])
            left = None
            if not progress and session:
                row = saved(con, case["id"])
                left = dict(row) if row["total"] > row["done"] else None
        return render(request, "link.html", user, status, case=case, consent=consent, error=error,
                      progress=progress, left=left,
                      names=names,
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

    def alive(case_id) -> bool:
        try:
            status = connector.status(case_id)
        except ConnectorError:
            return False
        return bool(status) and status.get("state") not in ("failed", "closed")

    def job_row(con, case_id):
        return con.execute("SELECT * FROM copy_jobs WHERE case_id = ?", (case_id,)).fetchone()

    def set_job(con, case_id, **values):
        columns = ", ".join(f"{name} = ?" for name in values)
        con.execute(f"UPDATE copy_jobs SET {columns}, updated_at = ? WHERE case_id = ?",
                    (*values.values(), clock.time(), case_id))
        con.commit()

    def fetch(case_id, info):
        """(bytes or None, whether the connector answered)."""
        try:
            return connector.media(case_id, info["ref"]), True
        except ConnectorError:
            return None, False

    def copy_files(username, case, files):
        """Copies newest first and records each file with its hash. A lost link pauses the job,
        so that files are never written off as missing just because nobody was there to ask."""
        case_id = case["id"]
        with database.connect() as con:
            job = job_row(con, case_id)
            done, copied, total_bytes = job["done"], job["copied"], int(job["bytes"])
            unsure, checked = [], clock.time()

            def store(message_id, info, data):
                nonlocal done, copied, total_bytes
                con.execute("INSERT INTO media (message_id, case_id, name, mime, size, sha256, data) "
                            "VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                            (message_id, case_id, info["name"], info["mime"], len(data or b""),
                             hashlib.sha256(data).hexdigest() if data is not None else "", data))
                done += 1
                copied += data is not None
                total_bytes += len(data or b"")
                set_job(con, case_id, done=done, copied=copied, bytes=total_bytes)

            with ThreadPoolExecutor(WORKERS) as pool:
                for at in range(0, len(files), WORKERS):
                    if job_row(con, case_id)["state"] != "running":
                        return
                    batch = files[at:at + WORKERS]
                    if total_bytes >= MAX_CASE_MEDIA:
                        results = [(None, True)] * len(batch)
                    else:
                        results = list(pool.map(lambda f: fetch(case_id, f[2]), batch))
                    broken = False
                    for (_, message_id, info), (data, answered) in zip(batch, results):
                        if data is not None:
                            store(message_id, info, data)
                        else:
                            unsure.append((message_id, info))
                            broken = broken or not answered
                    last = at + WORKERS >= len(files)
                    if unsure and (broken or last or clock.time() - checked >= CHECK_EVERY or not at):
                        if not alive(case_id):
                            set_job(con, case_id, state="paused")
                            return
                        if not broken:
                            for message_id, info in unsure:
                                store(message_id, info, None)
                            unsure, checked = [], clock.time()
                        elif last:
                            set_job(con, case_id, state="paused")
                            return
            if unsure:
                set_job(con, case_id, state="paused")
                return
            if job_row(con, case_id)["state"] != "running":
                return
            audit.record(con, username, "media.acquired",
                         f"{case['case_ref']} copied={copied} missing={done - copied}")
            unlinked = end_session(con, {"username": username}, case)
            set_job(con, case_id, state="finished", unlinked=int(unlinked))

    def start_copy(con, user, case, files, done=0, copied=0, total_bytes=0):
        """files: (timestamp, message id, media info). Returns at once; the work runs behind."""
        case_id = case["id"]
        files = sorted(files, key=lambda f: (f[0], f[1]), reverse=True)
        with guard:
            if case_id in active:
                return
            active.add(case_id)
        now = clock.time()
        con.execute("DELETE FROM copy_jobs WHERE case_id = ?", (case_id,))
        con.execute("INSERT INTO copy_jobs (case_id, state, total, done, copied, bytes, started_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (case_id, "running", done + len(files), done, copied, total_bytes, now, now))
        con.commit()
        username, case = user["username"], dict(case)

        def run():
            try:
                copy_files(username, case, files)
            except Exception:
                with database.connect() as con:
                    set_job(con, case_id, state="paused")
                raise
            finally:
                active.discard(case_id)

        launch(run)

    def saved(con, case_id):
        """Media messages from the linked device, and what has been recorded for them so far."""
        return con.execute(
            "SELECT COUNT(*) AS total, COUNT(md.message_id) AS done, COUNT(CASE WHEN md.sha256 <> '' THEN 1 END) AS copied, "
            "COALESCE(SUM(md.size), 0) AS bytes FROM messages m JOIN imports i ON i.id = m.import_id "
            "LEFT JOIN media md ON md.message_id = m.id "
            "WHERE m.case_id = ? AND i.date_order = 'linked' AND m.kind = 'media'", (case_id,)).fetchone()

    def progress_of(con, case_id):
        job = job_row(con, case_id)
        if not job:
            return None
        state = job["state"]
        if state == "running" and case_id not in active:
            state = "paused"
        total, done, copied = job["total"], job["done"], job["copied"]
        minutes = None
        rate_done, took = done, job["updated_at"] - job["started_at"]
        if state == "running" and rate_done >= 20 and took > 5:
            minutes = max(1, round((total - done) * took / rate_done / 60))
        messages = con.execute("SELECT COUNT(*) AS n FROM messages WHERE case_id = ?", (case_id,)).fetchone()["n"]
        return {"state": state, "total": total, "done": done, "copied": copied, "missing": done - copied,
                "percent": done * 100 // total if total else 100, "megabytes": round(job["bytes"] / 1024 / 1024),
                "minutes": minutes, "messages": messages, "unlinked": bool(job["unlinked"]),
                "full": job["bytes"] >= MAX_CASE_MEDIA}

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
                    unlinked=unlinked != "no", names=excluded_names(con, case_id))

    @routes.post("/cases/{case_id}/link")
    def start(request: Request, case_id: int, csrf: str = Form(), holder_scans: str = Form(""),
              exclude: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        case, consent = ready_case(con, case_id, user)
        number = re.sub(r"\D", "", case["holder_number"]).lstrip("0")
        if holder_scans != "yes":
            return page(request, user, case, consent, 400, "Confirm the statement before linking.")
        if len(number) < 10:
            return page(request, user, case, consent, 400,
                        "The case needs the holder's full WhatsApp number to check who scans.")
        if case_id in active:
            return back(case_id)
        con.execute("DELETE FROM copy_jobs WHERE case_id = ?", (case_id,))
        con.execute("INSERT INTO exclusions (case_id, names) VALUES (?,?) "
                    "ON CONFLICT (case_id) DO UPDATE SET names = excluded.names", (case_id, exclude.strip()[:2000]))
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
            return page(request, user, case, consent, status, message, session,
                        names=excluded_names(con, case_id))

        if not chats or in_scope != "yes":
            return refuse("Choose the chats and confirm that they are inside the consented scope.")
        try:
            found = connector.collect(case_id, chats)
        except ConnectorError as problem:
            return refuse(str(problem), 502)

        since, until = bounds(case)
        names = excluded_names(con, case_id)
        stored, files = 0, []
        if case_id in active:
            return back(case_id)
        for chat in found:
            if chat["id"] not in chats or is_excluded(names, chat["id"], chat["name"]):
                continue
            inside = [m for m in chat["messages"] if since <= m["ts"] <= until]
            kept = [(datetime.fromtimestamp(m["ts"], zone).strftime("%Y-%m-%d %H:%M:%S"),
                     case["holder_name"] if m["from_me"] else m["sender"], m["body"], m["kind"])
                    for m in inside]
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
            ids = {r["seq"]: r["id"] for r in con.execute(
                "SELECT id, seq FROM messages WHERE import_id = ?", (row["id"],)).fetchall()}
            files += [(m["ts"], ids[n], m["media"]) for n, m in enumerate(inside, 1) if m.get("media")]
            audit.record(con, user["username"], "chat.acquired",
                         f"{case['case_ref']} kept={len(kept)} zone={zone_name} sha256={digest}")
            stored += len(kept)
        if not stored:
            return refuse("Nothing new was found in the chosen chats. The device is still linked.")
        con.commit()  # keep the evidence before unlinking
        if files:
            start_copy(con, user, case, files)
            return RedirectResponse(f"/cases/{case_id}/ai", 303)
        if end_session(con, user, case):
            return RedirectResponse(f"/cases/{case_id}/ai", 303)
        return back(case_id, unlinked=False)

    @routes.post("/cases/{case_id}/link/cancel")
    def cancel(case_id: int, csrf: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = ready_case(con, case_id, user)
        con.execute("UPDATE copy_jobs SET state = 'stopped' WHERE case_id = ? AND state != 'finished'",
                    (case_id,))
        unlinked = end_session(con, user, case)
        con.execute("UPDATE copy_jobs SET unlinked = ? WHERE case_id = ?", (int(unlinked), case_id))
        return back(case_id, unlinked)

    @routes.get("/cases/{case_id}/link/progress")
    def progress(case_id: int, user=User, con=Db):
        load_case(con, case_id, user)
        return progress_of(con, case_id) or {"state": "none"}

    @routes.post("/cases/{case_id}/link/resume")
    def resume(request: Request, case_id: int, csrf: str = Form(), user=User, con=Db):
        """Copies only the files not yet recorded, for example after the server was restarted."""
        check_csrf(user, csrf)
        case, consent = ready_case(con, case_id, user)
        if case_id in active:
            return back(case_id)
        try:
            session = connector.status(case_id)
            if not session:
                raise ConnectorError("The linking session has ended. Messages already copied are saved.")
            found = connector.collect(case_id, [c["id"] for c in session.get("chats", [])])
        except ConnectorError as problem:
            return page(request, user, case, consent, 502, str(problem))

        # Match by what was stored. Where the counts differ, leave the file out rather than guess.
        wanted, offered = {}, {}
        for row in con.execute(
                "SELECT m.id, m.sent_at, m.sender, m.body, i.chat_name, md.message_id AS stored "
                "FROM messages m JOIN imports i ON i.id = m.import_id LEFT JOIN media md ON md.message_id = m.id "
                "WHERE m.case_id = ? AND i.date_order = 'linked' AND m.kind = 'media' ORDER BY m.id",
                (case_id,)).fetchall():
            key = (row["chat_name"], row["sent_at"], row["sender"], row["body"])
            wanted.setdefault(key, []).append((row["id"], row["stored"] is not None))
        since, until = bounds(case)
        for chat in found:
            for m in chat["messages"]:
                if m.get("media") and since <= m["ts"] <= until:
                    key = (chat["name"][:200], datetime.fromtimestamp(m["ts"], zone).strftime("%Y-%m-%d %H:%M:%S"),
                           case["holder_name"] if m["from_me"] else m["sender"], m["body"])
                    offered.setdefault(key, []).append((m["ts"], m["media"]))
        files = [(ts, message_id, info)
                 for key, rows in wanted.items() if len(offered.get(key, [])) == len(rows)
                 for (message_id, stored), (ts, info) in zip(rows, offered[key]) if not stored]
        if not files:
            return page(request, user, case, consent, 409, "No more files can be matched to the saved messages.",
                        session)
        so_far = saved(con, case_id)
        audit.record(con, user["username"], "media.resumed", f"{case['case_ref']} left={len(files)}")
        start_copy(con, user, case, files, so_far["done"], so_far["copied"], so_far["bytes"])
        return back(case_id)

    return routes
