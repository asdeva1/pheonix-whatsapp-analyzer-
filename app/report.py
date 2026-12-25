"""Case report as a print-ready page; the browser saves it as PDF, so every script shapes correctly."""
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request

from . import audit
from .chats import media_for, message_hash


def router(*, conn, current_user, load_case, render) -> APIRouter:
    routes = APIRouter()

    @routes.get("/cases/{case_id}/report")
    def report(request: Request, case_id: int, user=Depends(current_user), con=Depends(conn, scope="function")):
        case, consent = load_case(con, case_id, user)
        if not consent:
            raise HTTPException(409, "Record consent before making a report")
        imports = [dict(r) for r in con.execute(
            "SELECT * FROM imports WHERE case_id = ? ORDER BY id", (case_id,)).fetchall()]
        runs = [dict(r) for r in con.execute(
            "SELECT * FROM ai_runs WHERE case_id = ? ORDER BY id", (case_id,)).fetchall()]
        findings, rejected, unreviewed = [], 0, 0
        for row in con.execute("SELECT f.* FROM ai_findings f JOIN ai_runs r ON r.id = f.run_id "
                               "WHERE r.case_id = ? ORDER BY f.id", (case_id,)).fetchall():
            if row["verdict"] != "confirmed":
                rejected += row["verdict"] == "rejected"
                unreviewed += not row["verdict"]
                continue
            ids = json.loads(row["message_ids"])
            cited = [dict(m) for m in con.execute(
                f"SELECT * FROM messages WHERE case_id = ? AND id IN ({','.join('?' * len(ids))}) "
                "ORDER BY sent_at, seq", [case_id, *ids]).fetchall()]
            for m in cited:
                m["altered"] = m["sha256"] != message_hash(m["sent_at"], m["sender"], m["body"])
            files = media_for(con, [m["id"] for m in cited])
            findings.append({**dict(row), "cited": cited, "files": files})
        data = {"case": dict(case), "consent": dict(consent), "imports": imports, "runs": runs,
                "findings": findings, "rejected": rejected, "unreviewed": unreviewed}
        cloud = con.execute("SELECT * FROM cloud_consents WHERE case_id = ?", (case_id,)).fetchone()
        data["cloud"] = dict(cloud) if cloud else None
        generated = audit.now()
        reference = hashlib.sha256(json.dumps([data, user["username"], generated], sort_keys=True,
                                              default=str).encode()).hexdigest()
        audit.record(con, user["username"], "report.generated", f"{case['case_ref']} sha256={reference}")
        head = con.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        return render(request, "report.html", user, **data, generated=generated, reference=reference,
                      head=head, intact=audit.verify(con), preparer=user["full_name"] or user["username"])

    return routes
