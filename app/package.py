"""The whole case as one package with hashes, and afterwards deleting its media files from the server.

Deleting is offered only when a downloaded package holds every media file that would go. It removes the files,
and the stored packages that contain them; messages, findings, reports, consent and every hash stay.
Chats excluded from the case are never packaged, so their files are never deleted.
"""
import hashlib
import json
import mimetypes
import secrets
import sqlite3
import zipfile

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from . import audit, db, excluded
from .export import altered, cell, file_sha, table


def router(*, database, conn, current_user, check_csrf, load_case, render, pages) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    folder = database.data_dir / "exports"

    def kept_chats(con, case_id):
        return con.execute(f"SELECT i.id, i.chat_name, (SELECT COUNT(*) FROM messages m WHERE m.import_id = i.id) "
                           f"AS messages FROM imports i WHERE i.case_id = ? AND i.id NOT IN "
                           f"(SELECT import_id FROM chat_exclusions) ORDER BY i.id", (case_id,)).fetchall()

    def stored_media(con, case_id) -> list:
        """Files of kept chats whose content is still on the server."""
        return con.execute(f"SELECT md.message_id, md.mime, md.size, md.sha256, m.import_id FROM media md JOIN messages m "
                           f"ON m.id = md.message_id WHERE md.case_id = ? AND md.data IS NOT NULL AND m.{excluded.KEPT} "
                           f"ORDER BY md.message_id", (case_id,)).fetchall()

    def latest(con, case_id, downloaded=False):
        extra = " AND downloaded_at <> ''" if downloaded else ""
        return con.execute(f"SELECT * FROM case_exports WHERE case_id = ?{extra} ORDER BY id DESC LIMIT 1",
                           (case_id,)).fetchone()

    def covers(row, media) -> bool:
        return bool(row) and {m["message_id"] for m in media} <= set(json.loads(row["media_ids"]))

    def may_delete(con, case, user) -> bool:
        return user["role"] == "admin" or case["created_by"] == user["username"]

    def page(request, user, con, case, status=200, error=None):
        media = stored_media(con, case["id"])
        chats = [dict(c) | {"media": sum(m["import_id"] == c["id"] for m in media)} for c in kept_chats(con, case["id"])]
        left_out = con.execute("SELECT i.chat_name FROM imports i JOIN chat_exclusions x ON x.import_id = i.id "
                               "WHERE i.case_id = ? ORDER BY i.id", (case["id"],)).fetchall()
        row, downloaded = latest(con, case["id"]), latest(con, case["id"], downloaded=True)
        deleted = con.execute("SELECT COUNT(*) AS n, MAX(deleted_at) AS at FROM media WHERE case_id = ? "
                              "AND deleted_at <> ''", (case["id"],)).fetchone()
        return render(request, "package.html", user, status, error=error, case=case, chats=chats, left_out=left_out,
                      export=row, media_files=len(media), ready=bool(media) and covers(downloaded, media),
                      allowed=may_delete(con, case, user), deleted=deleted)

    @routes.get("/cases/{case_id}/package")
    def show(request: Request, case_id: int, user=User, con=Db):
        case, _ = load_case(con, case_id, user)
        return page(request, user, con, case)

    @routes.post("/cases/{case_id}/package")
    def make(request: Request, case_id: int, csrf: str = Form(), user=User, con=Db):
        check_csrf(user, csrf)
        case, consent = load_case(con, case_id, user)
        chats = kept_chats(con, case_id)
        if not chats:
            return page(request, user, con, case, 400, "There are no chats to export yet.")
        media = stored_media(con, case_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f"{case['case_ref']}-case-{audit.now()[:10]}-{secrets.token_hex(4)}.zip"
        listed, attached = [], {}

        def refuse(why):
            (folder / name).unlink(missing_ok=True)
            audit.record(con, user["username"], "case.export_refused", f"{case['case_ref']} {why}")
            con.commit()
            raise HTTPException(409, f"{why} Nothing was exported.")

        with zipfile.ZipFile(folder / name, "w", zipfile.ZIP_DEFLATED) as archive:
            def add(path, data):
                archive.writestr(path, data)
                listed.append([path, hashlib.sha256(data).hexdigest()])

            for item in media:   # one file in memory at a time
                data = bytes(con.execute("SELECT data FROM media WHERE message_id = ?",
                                         (item["message_id"],)).fetchone()["data"])
                if hashlib.sha256(data).hexdigest() != item["sha256"]:
                    refuse(f"The file of MSG-{item['message_id']:06d} no longer matches its hash.")
                path = f"media/MSG-{item['message_id']:06d}{mimetypes.guess_extension(item['mime'].split(';')[0]) or '.bin'}"
                add(path, data)
                attached[item["message_id"]] = path
            for chat in chats:
                rows = con.execute("SELECT * FROM messages WHERE import_id = ? ORDER BY seq", (chat["id"],)).fetchall()
                bad = {m["id"] for m in rows if altered(m)}
                add(f"messages-{chat['id']}.csv", table(
                    [["message_id", "sent_at", "sender", "message", "file", "sha256", "hash_ok"]] +
                    [[f"MSG-{m['id']:06d}", m["sent_at"], cell(m["sender"]), cell(m["body"]),
                      attached.get(m["id"], ""), m["sha256"], "NO" if m["id"] in bad else "yes"] for m in rows]))
                add(f"chat-{chat['id']}.html", pages.env.get_template("export_chat.html").render(
                    case=case, chat=con.execute("SELECT * FROM imports WHERE id = ?", (chat["id"],)).fetchone(),
                    rows=rows, files=attached, bad=bad, made=audit.now(), by=user["full_name"] or user["username"],
                    scope="all").encode())
            signed = con.execute("SELECT file_data, file_sha256 FROM consents WHERE case_id = ?", (case_id,)).fetchone()
            if signed:
                data = bytes(signed["file_data"])
                if hashlib.sha256(data).hexdigest() != signed["file_sha256"]:
                    refuse("The signed consent form no longer matches its hash.")
                add("consent-form" + (".pdf" if data.startswith(b"%PDF") else ".bin"), data)
            included = {r["id"] for r in con.execute(
                f"SELECT id FROM messages WHERE case_id = ? AND {excluded.KEPT}", (case_id,)).fetchall()}
            findings = [[f["finding"], " ".join(f"MSG-{i:06d}" for i in json.loads(f["message_ids"])), f["verdict"],
                         f["reviewed_by"], f["reviewed_at"]] for f in con.execute(
                "SELECT f.* FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id WHERE r.case_id = ? ORDER BY f.id",
                (case_id,)).fetchall() if set(json.loads(f["message_ids"])) <= included]
            add("findings.csv", table([["finding", "messages", "verdict", "reviewed_by", "reviewed_at"]] +
                                      [[cell(v) for v in row] for row in findings]))
            archive.writestr("manifest.csv", table([["file", "sha256"]] + listed))
        digest, size = file_sha(folder / name), (folder / name).stat().st_size
        con.execute("INSERT INTO case_exports (case_id, file_name, sha256, size, chat_ids, media_ids, created_by, "
                    "created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (case_id, name, digest, size, json.dumps([c["id"] for c in chats]),
                     json.dumps([m["message_id"] for m in media]), user["username"], audit.now()))
        audit.record(con, user["username"], "case.exported",
                     f"{case['case_ref']} chats={len(chats)} media={len(media)} sha256={digest}")
        return RedirectResponse(f"/cases/{case_id}/package", 303)

    @routes.get("/cases/{case_id}/package/{export_id}/download")
    def download(case_id: int, export_id: int, user=User, con=Db):
        case, _ = load_case(con, case_id, user)
        row = con.execute("SELECT * FROM case_exports WHERE id = ? AND case_id = ?", (export_id, case_id)).fetchone()
        if not row:
            raise HTTPException(404, "No such export")
        if set(json.loads(row["chat_ids"])) & excluded.ids(con, case_id):
            raise HTTPException(409, "A chat in this package is now excluded from the case. Export the case again.")
        path = folder / row["file_name"]
        if not path.is_file():
            raise HTTPException(404, "The package is no longer on the server.")
        if file_sha(path) != row["sha256"]:
            audit.record(con, user["username"], "export.hash_mismatch", f"{case['case_ref']} case-export={export_id}")
            con.commit()
            raise HTTPException(409, "The stored package no longer matches its hash")
        con.execute("UPDATE case_exports SET downloaded_at = ? WHERE id = ?", (audit.now(), export_id))
        audit.record(con, user["username"], "case.export_downloaded", f"{case['case_ref']} export={export_id}")
        return FileResponse(path, media_type="application/zip", filename=row["file_name"],
                            headers={"Content-Encoding": "identity"})

    @routes.post("/cases/{case_id}/package/delete-media")
    def delete(request: Request, case_id: int, csrf: str = Form(), opened: str = Form(""), case_ref: str = Form(""),
               user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        if not may_delete(con, case, user):
            raise HTTPException(403, "Only the person who created the case, or an admin, can delete its media")
        if isinstance(con, sqlite3.Connection):
            con.execute("PRAGMA secure_delete = ON")   # overwrite the freed space, not only unlink it
        db.lock(con)
        media = stored_media(con, case_id)
        if not media:
            return page(request, user, con, case, 409, "There are no media files to delete.")
        if not covers(latest(con, case_id, downloaded=True), media):
            return page(request, user, con, case, 409,
                        "Export the whole case and download it first, so that it holds every file.")
        if con.execute("SELECT 1 AS x FROM ai_runs WHERE case_id = ? AND status IN ('running', 'queued')",
                       (case_id,)).fetchone():
            return page(request, user, con, case, 409, "An analysis of this case is waiting or running.")
        if opened != "yes" or case_ref.strip() != case["case_ref"]:
            return page(request, user, con, case, 400, "Tick the box and type the case number exactly.")
        now = audit.now()
        for item in media:
            con.execute("UPDATE media SET data = NULL, deleted_at = ? WHERE message_id = ?", (now, item["message_id"]))
        packages = [r["file_name"] for r in con.execute(
            "SELECT file_name FROM case_exports WHERE case_id = ?", (case_id,)).fetchall()]
        packages += [r["file_name"] for r in con.execute(
            "SELECT file_name, files FROM exports WHERE case_id = ?", (case_id,)).fetchall()
            if any(path.startswith("media/") for path, _ in json.loads(r["files"]))]
        audit.record(con, user["username"], "case.media_deleted",
                     f"{case['case_ref']} files={len(media)} bytes={sum(m['size'] for m in media)}")
        con.commit()
        for name in packages:
            (folder / name).unlink(missing_ok=True)
        return RedirectResponse(f"/cases/{case_id}/package", 303)

    return routes
