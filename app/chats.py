"""Import and read chat exports. Only messages inside the consented date range are stored."""
import hashlib
import io
import json
import sqlite3
import zipfile

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import RedirectResponse

from . import excluded
from . import audit, parser, triggers

PAGE_SIZE = 100
MAX_TEXT = 20 * 1024 * 1024
ORDERS = {"auto": "Detect", "dmy": "Day/month/year", "mdy": "Month/day/year"}


def read_export(content: bytes) -> str:
    """Text of a .txt export, or of the single .txt inside an export .zip."""
    if content.startswith(b"PK"):
        try:
            archive = zipfile.ZipFile(io.BytesIO(content))
            names = [i for i in archive.infolist() if i.filename.lower().endswith(".txt")]
            if len(names) != 1:
                raise parser.ParseError("The zip must contain exactly one .txt chat file.")
            with archive.open(names[0]) as handle:
                content = handle.read(MAX_TEXT + 1)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
            raise parser.ParseError("That zip file cannot be read.")
    if len(content) > MAX_TEXT:
        raise parser.ParseError("The chat text is larger than 20 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise parser.ParseError("The chat file is not UTF-8 text.")
    if "\x00" in text:
        raise parser.ParseError("The file is not a text chat export.")
    return text


def message_hash(sent_at: str, sender: str, body: str) -> str:
    return hashlib.sha256(json.dumps([sent_at, sender, body]).encode()).hexdigest()


# Only types a browser shows without running anything; all others are downloaded.
INLINE = {"image/jpeg", "image/png", "image/webp", "image/gif", "audio/ogg", "audio/mpeg", "audio/mp4",
          "audio/aac", "video/mp4", "application/pdf"}


def media_for(con, message_ids: list) -> dict:
    """What is known about the files sent with these messages, without their content."""
    found = {}
    for start in range(0, len(message_ids), 500):
        batch = message_ids[start:start + 500]
        for row in con.execute(
                f"SELECT message_id, name, mime, size, sha256, deleted_at FROM media WHERE message_id IN "
                f"({','.join('?' * len(batch))})", batch).fetchall():
            found[row["message_id"]] = dict(row) | {"type": row["mime"].split(";")[0]}
    return found


def like(term: str) -> str:
    escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def router(*, conn, current_user, check_csrf, load_case, render, max_upload) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)

    def page(request, user, con, case, consent, status=200, error=None, chat=0, q="", number=1):
        imports = con.execute("SELECT * FROM imports WHERE case_id = ? ORDER BY id",
                              (case["id"],)).fetchall()
        where, params = "case_id = ?", [case["id"]]
        if chat:
            where += " AND import_id = ?"
            params.append(chat)
        if q:
            where += " AND (LOWER(body) LIKE ? ESCAPE '\\' OR LOWER(sender) LIKE ? ESCAPE '\\')"
            params += [like(q), like(q)]
        total = con.execute(f"SELECT COUNT(*) AS n FROM messages WHERE {where}", params).fetchone()["n"]
        last = max(1, -(-total // PAGE_SIZE))
        number = min(max(number, 1), last)
        rows = con.execute(
            f"SELECT * FROM messages WHERE {where} ORDER BY sent_at, import_id, seq LIMIT ? OFFSET ?",
            [*params, PAGE_SIZE, (number - 1) * PAGE_SIZE]).fetchall()
        altered = {r["id"] for r in rows
                   if r["sha256"] != message_hash(r["sent_at"], r["sender"], r["body"])}
        return render(request, "chats.html", user, status, error=error, case=case, consent=consent,
                      media=media_for(con, [r["id"] for r in rows]), rules=triggers.for_case(con, case["id"]),
                      imports=imports, rows=rows, left_out=excluded.ids(con, case["id"]), altered=altered, total=total, chat=chat, q=q,
                      number=number, last=last, orders=ORDERS)

    @routes.get("/cases/{case_id}/messages")
    def messages(request: Request, case_id: int, chat: int = 0, q: str = "", number: int = 1,
                 user=User, con=Db):
        case, consent = load_case(con, case_id, user)
        q = q.strip()[:200]
        audit.record(con, user["username"], "messages.searched" if q else "messages.viewed",
                     f"{case['case_ref']} {q}".strip())
        return page(request, user, con, case, consent, chat=chat, q=q, number=number)

    @routes.get("/cases/{case_id}/media/{message_id}")
    def file(case_id: int, message_id: int, user=User, con=Db):
        case, _ = load_case(con, case_id, user)
        row = con.execute("SELECT mime, sha256, data FROM media WHERE message_id = ? AND case_id = ?",
                          (message_id, case_id)).fetchone()
        if not row or row["data"] is None:
            raise HTTPException(404, "No such file")
        data, kind = bytes(row["data"]), row["mime"].split(";")[0]
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            audit.record(con, user["username"], "media.hash_mismatch", f"{case['case_ref']} MSG-{message_id:06d}")
            con.commit()
            raise HTTPException(409, "The stored file no longer matches its hash")
        headers = {}
        if kind not in INLINE:
            kind = "application/octet-stream"
            headers["Content-Disposition"] = f'attachment; filename="MSG-{message_id:06d}.bin"'
            audit.record(con, user["username"], "media.downloaded", f"{case['case_ref']} MSG-{message_id:06d}")
        return Response(data, media_type=kind, headers=headers)

    @routes.post("/cases/{case_id}/imports")
    def import_chat(request: Request, case_id: int, export_file: UploadFile, csrf: str = Form(),
                    chat_name: str = Form(), date_order: str = Form("auto"),
                    in_scope: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        case, consent = load_case(con, case_id, user)
        if not consent:
            raise HTTPException(409, "Record consent before importing chats")

        def refuse(message):
            return page(request, user, con, case, consent, 400, message)

        name = chat_name.strip()
        if not name or len(name) > 200:
            return refuse("Name the chat.")
        if in_scope != "yes":
            return refuse("Confirm that this chat is inside the consented scope.")
        if date_order not in ORDERS:
            return refuse("Unknown date order.")
        content = export_file.file.read(max_upload + 1)
        if len(content) > max_upload:
            return refuse("The file is larger than 4 MB.")
        try:
            found, order = parser.parse(read_export(content), date_order)
        except parser.ParseError as error:
            return refuse(str(error))
        kept = [m for m in found if case["scope_from"] <= m.sent_at[:10] <= case["scope_to"]]
        if not kept:
            return refuse("No messages fall inside the consented date range. Nothing was stored.")
        digest = hashlib.sha256(content).hexdigest()
        row = con.execute(
            "INSERT INTO imports (case_id, chat_name, file_name, file_sha256, date_order, "
            "found, kept, imported_by, imported_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (case_id, name, (export_file.filename or "")[:200], digest, order, len(found),
             len(kept), user["username"], audit.now())).fetchone()
        if not row:
            return refuse("This exact file is already imported in this case.")
        con.executemany(
            "INSERT INTO messages (import_id, case_id, seq, sent_at, sender, body, kind, sha256) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(row["id"], case_id, n, m.sent_at, m.sender, m.body, m.kind,
              message_hash(m.sent_at, m.sender, m.body)) for n, m in enumerate(kept, 1)])
        audit.record(con, user["username"], "chat.imported",
                     f"{case['case_ref']} kept={len(kept)}/{len(found)} sha256={digest}")
        return RedirectResponse(f"/cases/{case_id}/messages?chat={row['id']}", 303)

    return routes
