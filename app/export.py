"""A chat opened at a finding, and its export as a zip with a SHA-256 for every file and for the package."""
import csv
import hashlib
import io
import json
import mimetypes
import secrets
import zipfile

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from . import audit, excluded, triggers
from .chats import media_for, message_hash

PAGE = 100


def file_sha(path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def cell(value) -> str:
    """A message must never run as a formula when the CSV is opened in a spreadsheet."""
    value = str(value)
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def table(rows) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def altered(m) -> bool:
    return m["sha256"] != message_hash(m["sent_at"], m["sender"], m["body"])


def router(*, database, conn, current_user, check_csrf, load_case, render, pages) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    folder = database.data_dir / "exports"

    def one_chat(con, case_id, import_id):
        chat = con.execute("SELECT * FROM imports WHERE id = ? AND case_id = ?", (import_id, case_id)).fetchone()
        if not chat:
            raise HTTPException(404, "No such chat")
        return chat

    def cited_ids(con, case_id, finding_id) -> set:
        if not finding_id:
            return set()
        row = con.execute("SELECT f.message_ids FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id "
                          "WHERE f.id = ? AND r.case_id = ?", (finding_id, case_id)).fetchone()
        if not row:
            raise HTTPException(404, "No such finding")
        return set(json.loads(row["message_ids"]))

    def messages_in(con, import_id) -> list:
        return con.execute("SELECT * FROM messages WHERE import_id = ? ORDER BY seq", (import_id,)).fetchall()

    @routes.get("/cases/{case_id}/chat/{import_id}")
    def view(request: Request, case_id: int, import_id: int, finding: int = 0, q: str = "", match: int = 1,
             page: int = 0, user=User, con=Db):
        case, consent = load_case(con, case_id, user)
        chat = one_chat(con, case_id, import_id)
        cited = cited_ids(con, case_id, finding)
        rows = messages_in(con, import_id)
        q = q.strip()[:200]
        hits = [i for i, m in enumerate(rows)
                if q and (q.lower() in m["body"].lower() or q.lower() in m["sender"].lower())]
        match = min(max(match, 1), len(hits)) if hits else 0
        if match:
            focus = hits[match - 1]
        else:
            focus = next((i for i, m in enumerate(rows) if m["id"] in cited), 0)
        last = max(1, -(-len(rows) // PAGE))
        page = min(max(page or focus // PAGE + 1, 1), last)
        shown = rows[(page - 1) * PAGE:page * PAGE]
        bad = {m["id"] for m in rows if altered(m)}
        audit.record(con, user["username"], "chat.searched" if q else "chat.viewed",
                     f"{case['case_ref']} chat={import_id} {q}".strip())
        return render(request, "chat.html", user, case=case, chat=chat, rows=shown, total=len(rows),
                      cited=cited, finding=finding, q=q, left_out=import_id in excluded.ids(con, case_id), match=match, matches=len(hits),
                      hit_ids={rows[i]["id"] for i in hits}, current=rows[focus]["id"] if match else 0,
                      page_number=page, last=last, bad=bad, media=media_for(con, [m["id"] for m in shown]),
                      rules=triggers.for_case(con, case_id))

    @routes.post("/cases/{case_id}/chat/{import_id}/export")
    def make(case_id: int, import_id: int, csrf: str = Form(), scope: str = Form("all"), finding: int = Form(0),
             media: str = Form(""), readable: str = Form(""), sheet: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        chat = one_chat(con, case_id, import_id)
        if import_id in excluded.ids(con, case_id):
            raise HTTPException(409, "This chat is excluded from the case. Include it again to export it.")
        rows = messages_in(con, import_id)
        if scope == "cited":
            cited = cited_ids(con, case_id, finding)
            rows = [m for m in rows if m["id"] in cited]
        if not rows or scope not in ("all", "cited") or not (readable or sheet):
            raise HTTPException(400, "Choose what to export: the readable copy, the spreadsheet, or both.")
        known = media_for(con, [m["id"] for m in rows]) if media else {}
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f"{case['case_ref']}-chat{import_id}-{audit.now()[:10]}-{secrets.token_hex(4)}.zip"
        listed, attached = [], {}
        with zipfile.ZipFile(folder / name, "w", zipfile.ZIP_DEFLATED) as archive:
            def add(path, data):
                archive.writestr(path, data)
                listed.append([path, hashlib.sha256(data).hexdigest()])

            for message_id, info in known.items():   # one file in memory at a time
                if not info["sha256"] or info["deleted_at"]:
                    continue
                data = bytes(con.execute("SELECT data FROM media WHERE message_id = ?",
                                         (message_id,)).fetchone()["data"])
                if hashlib.sha256(data).hexdigest() != info["sha256"]:
                    archive.close()
                    (folder / name).unlink()
                    audit.record(con, user["username"], "media.hash_mismatch",
                                 f"{case['case_ref']} MSG-{message_id:06d}")
                    con.commit()
                    raise HTTPException(409, f"The file of MSG-{message_id:06d} no longer matches its hash. "
                                             "Nothing was exported.")
                path = f"media/MSG-{message_id:06d}{mimetypes.guess_extension(info['type']) or '.bin'}"
                add(path, data)
                attached[message_id] = path
            if sheet:
                add("messages.csv", table(
                    [["message_id", "sent_at", "sender", "message", "file", "sha256", "hash_ok"]] +
                    [[f"MSG-{m['id']:06d}", m["sent_at"], cell(m["sender"]), cell(m["body"]),
                      attached.get(m["id"], ""), m["sha256"], "NO" if altered(m) else "yes"] for m in rows]))
            if readable:
                add("chat.html", pages.env.get_template("export_chat.html").render(
                    case=case, chat=chat, rows=rows, files=attached, bad={m["id"] for m in rows if altered(m)},
                    made=audit.now(), by=user["full_name"] or user["username"], scope=scope).encode())
            archive.writestr("manifest.csv", table([["file", "sha256"]] + listed))
        digest, size = file_sha(folder / name), (folder / name).stat().st_size
        export_id = con.execute(
            "INSERT INTO exports (case_id, import_id, file_name, sha256, size, messages, files, scope, "
            "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id",
            (case_id, import_id, name, digest, size, len(rows),
             json.dumps(listed), scope, user["username"], audit.now())).fetchall()[0]["id"]
        audit.record(con, user["username"], "chat.exported",
                     f"{case['case_ref']} export={export_id} messages={len(rows)} sha256={digest}")
        return RedirectResponse(f"/cases/{case_id}/exports/{export_id}", 303)

    def saved(con, case_id, export_id, user):
        case, _ = load_case(con, case_id, user)
        row = con.execute("SELECT * FROM exports WHERE id = ? AND case_id = ?", (export_id, case_id)).fetchone()
        if not row:
            raise HTTPException(404, "No such export")
        return case, row

    def shown(request, user, case, row, checked=None, certificate=False):
        return render(request, "certificate.html" if certificate else "export.html", user, case=case,
                      export=row, files=json.loads(row["files"]), checked=checked)

    @routes.get("/cases/{case_id}/exports/{export_id}")
    def ready(request: Request, case_id: int, export_id: int, user=User, con=Db):
        case, row = saved(con, case_id, export_id, user)
        return shown(request, user, case, row)

    @routes.get("/cases/{case_id}/exports/{export_id}/certificate")
    def certificate(request: Request, case_id: int, export_id: int, user=User, con=Db):
        case, row = saved(con, case_id, export_id, user)
        audit.record(con, user["username"], "export.certificate", f"{case['case_ref']} export={export_id}")
        return shown(request, user, case, row, certificate=True)

    @routes.get("/cases/{case_id}/exports/{export_id}/download")
    def download(case_id: int, export_id: int, user=User, con=Db):
        case, row = saved(con, case_id, export_id, user)
        if row["import_id"] in excluded.ids(con, case_id):
            raise HTTPException(409, "This chat is now excluded from the case. Include it again to download it.")
        path = folder / row["file_name"]
        if not path.is_file():
            raise HTTPException(404, "The package is no longer on the server. Export the chat again.")
        if file_sha(path) != row["sha256"]:
            audit.record(con, user["username"], "export.hash_mismatch", f"{case['case_ref']} export={export_id}")
            con.commit()
            raise HTTPException(409, "The stored package no longer matches its hash")
        audit.record(con, user["username"], "export.downloaded", f"{case['case_ref']} export={export_id}")
        # already compressed, so not to be compressed again on the way out
        return FileResponse(path, media_type="application/zip", filename=row["file_name"],
                            headers={"Content-Encoding": "identity"})

    @routes.post("/cases/{case_id}/exports/{export_id}/check")
    def check(request: Request, case_id: int, export_id: int, csrf: str = Form(), digest: str = Form(""),
              file: UploadFile | None = None, user=User, con=Db):
        check_csrf(user, csrf)
        case, row = saved(con, case_id, export_id, user)
        given = digest.strip().lower()
        if file is not None and file.filename:
            given = hashlib.file_digest(file.file, "sha256").hexdigest()
        checked = given == row["sha256"]
        audit.record(con, user["username"], "export.checked",
                     f"{case['case_ref']} export={export_id} match={checked} sha256={given[:64]}")
        return shown(request, user, case, row, checked=checked)

    return routes
