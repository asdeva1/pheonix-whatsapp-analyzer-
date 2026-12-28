"""Case report as a print-ready page; the browser saves it as PDF, so every script shapes correctly."""
import hashlib
import json
import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, cost, credits, engines, excluded, usage, writeup
from .ai import cloud_allowed, cloud_record
from .chats import media_for, message_hash
from .llm import LLMError


def confirmed(con, case_id: int, run_id: int) -> list:
    findings, out = [], excluded.ids(con, case_id)
    for row in con.execute("SELECT * FROM ai_findings WHERE run_id = ? AND verdict = 'confirmed' ORDER BY id",
                           (run_id,)).fetchall():
        ids = json.loads(row["message_ids"])
        cited = [dict(m) for m in con.execute(
            f"SELECT m.*, i.chat_name FROM messages m JOIN imports i ON i.id = m.import_id "
            f"WHERE m.case_id = ? AND m.id IN ({','.join('?' * len(ids))}) ORDER BY m.sent_at, m.seq",
            [case_id, *ids]).fetchall()]
        if any(m["import_id"] in out for m in cited):
            continue
        for m in cited:
            m["altered"] = m["sha256"] != message_hash(m["sent_at"], m["sender"], m["body"])
        findings.append({**dict(row), "cited": cited, "files": media_for(con, [m["id"] for m in cited])})
    return findings


def router(*, conn, current_user, check_csrf, load_case, render, llm, claude, writer) -> APIRouter:
    routes = APIRouter()

    def writers(con, case_id):
        """The model that writes by default (low cost), and the paid upgrade if there is one."""
        if not claude or not cloud_allowed(con, case_id):
            return llm, None
        return claude, writer if writer and writer.name != claude.name else None

    def page(request, user, con, case, consent, run_id=0, annex=0, status=200, error=None):
        imports = [dict(r) for r in con.execute(
            "SELECT * FROM imports WHERE case_id = ? ORDER BY id", (case["id"],)).fetchall()]
        out = excluded.ids(con, case["id"])
        asked = [dict(r) for r in con.execute(
            "SELECT r.*, (SELECT COUNT(*) FROM ai_findings f WHERE f.run_id = r.id AND f.verdict = 'confirmed') "
            "AS confirmed FROM ai_runs r WHERE r.case_id = ? ORDER BY r.id DESC", (case["id"],)).fetchall()]
        run = next((r for r in asked if r["id"] == run_id), None) or \
            next((r for r in asked if r["confirmed"]), asked[0] if asked else None)
        findings, rejected, unreviewed, analysis, stale, price = [], 0, 0, None, False, None
        model, upgrade = writers(con, case["id"])
        if run:
            findings = confirmed(con, case["id"], run["id"])
            hidden = {r["id"] for r in con.execute(
                f"SELECT id FROM messages WHERE case_id = ? AND NOT ({excluded.KEPT})", (case["id"],)).fetchall()}
            for row in con.execute("SELECT verdict, message_ids FROM ai_findings WHERE run_id = ?",
                                   (run["id"],)).fetchall():
                if hidden & set(json.loads(row["message_ids"])):
                    continue
                rejected += row["verdict"] == "rejected"
                unreviewed += not row["verdict"]
            saved = con.execute("SELECT * FROM ai_reports WHERE run_id = ?", (run["id"],)).fetchone()
            if saved and saved["findings_sha"] == writeup.digest(findings):
                analysis = {**json.loads(saved["body"]), "model": saved["model"],
                            "by": saved["created_by"], "at": saved["created_at"]}
            else:
                stale = bool(saved)
            if findings and model:
                size = len(writeup.prompt(run["question"], findings).encode())
                price = "free" if model is llm else cost.shown(cost.estimate(model.name, size, 1, answer=4000))
        cited_imports = {m["import_id"] for f in findings for m in f["cited"]}
        data = {"case": dict(case), "consent": dict(consent), "run": run, "findings": findings,
                "analysis": analysis, "rejected": rejected, "unreviewed": unreviewed,
                "imports": [i for i in imports if i["id"] not in out and (annex or i["id"] in cited_imports)],
                "excluded": excluded.summary(con, case["id"]),
                "totals": {"chats": len(imports), "messages": sum(i["kept"] for i in imports),
                           "sha256": hashlib.sha256("".join(sorted(i["file_sha256"] for i in imports))
                                                    .encode()).hexdigest()}}
        cloud = cloud_record(con, case["id"])
        data["cloud"] = dict(cloud) if cloud else None
        generated = audit.now()
        reference = hashlib.sha256(json.dumps([data, user["username"], generated], sort_keys=True,
                                              default=str).encode()).hexdigest()
        audit.record(con, user["username"], "report.generated", f"{case['case_ref']} sha256={reference}")
        head = con.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        return render(request, "report.html", user, status, **data, annex=annex, error=error, stale=stale,
                      choices=[r for r in asked if r["confirmed"]], writer=model.name if model else None,
                      price=price, deep_credits=credits.DEEP_REPORT if credits.charged(con, case["org_id"]) else None,
                      upgrade=upgrade.name if upgrade else None, upgrade_price=usage.sonnet_price(), generated=generated, reference=reference, head=head,
                      intact=audit.verify(con), preparer=user["full_name"] or user["username"])

    def loaded(con, case_id, user):
        case, consent = load_case(con, case_id, user)
        if not consent:
            raise HTTPException(409, "Record consent before making a report")
        return case, consent

    @routes.get("/cases/{case_id}/report")
    def report(request: Request, case_id: int, run: int = 0, annex: int = 0, user=Depends(current_user),
               con=Depends(conn, scope="function")):
        case, consent = loaded(con, case_id, user)
        return page(request, user, con, case, consent, run, annex)

    @routes.post("/cases/{case_id}/report")
    def write(request: Request, case_id: int, csrf: str = Form(), run: int = Form(), level: str = Form(""),
              user=Depends(current_user), con=Depends(conn, scope="function")):
        check_csrf(user, csrf)
        case, consent = loaded(con, case_id, user)
        row = con.execute("SELECT question FROM ai_runs WHERE id = ? AND case_id = ?", (run, case_id)).fetchone()
        findings = confirmed(con, case_id, run) if row else []
        model, upgrade = writers(con, case_id)
        if level == "deep":
            model = upgrade
        if not findings or not model:
            raise HTTPException(409, "Confirm at least one finding, and allow an AI, before writing the analysis")
        text = writeup.prompt(row["question"], findings)
        if len(text.encode()) > writeup.MAX_BYTES:
            return page(request, user, con, case, consent, run, status=400,
                        error="Too much evidence for one report. Reject the weaker findings or ask a narrower question.")
        ref = f"report:{run}:{secrets.token_hex(4)}"
        if level == "deep" and not credits.charge(con, case["org_id"], user["user_id"], credits.DEEP_REPORT,
                                                    f"Deep report · {case['case_ref']}", ref, user["username"]):
            return page(request, user, con, case, consent, run, status=402,
                        error=credits.short(con, case["org_id"], user["user_id"], credits.DEEP_REPORT))
        con.commit()   # the model can take a while; do not hold a transaction open
        try:
            body = writeup.clean(model.ask(writeup.SYSTEM, text, writeup.SCHEMA), findings)
        except LLMError as problem:
            credits.give_back(con, ref, "Report was not written, returned")
            return page(request, user, con, case, consent, run, status=502, error=engines.clean(str(problem)))
        except Exception:
            credits.give_back(con, ref, "Report was not written, returned")
            con.commit()   # the error below would undo it
            raise
        con.execute("DELETE FROM ai_reports WHERE run_id = ?", (run,))
        con.execute("INSERT INTO ai_reports VALUES (?,?,?,?,?,?)",
                    (run, json.dumps(body, ensure_ascii=False), model.name, writeup.digest(findings),
                     user["username"], audit.now()))
        audit.record(con, user["username"], "report.written", f"{case['case_ref']} run={run} model={model.name}")
        if level == "deep":   # charged only once it has been written
            audit.record(con, user["username"], "report.sonnet",
                         f"{case['case_ref']} run={run} price=₹{usage.sonnet_price()}")
        return RedirectResponse(f"/cases/{case_id}/report?run={run}", 303)

    return routes
