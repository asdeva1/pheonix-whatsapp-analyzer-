"""Chats left out of a case after copying. They stay stored with their hashes; analysis, report and export skip them."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit

# A condition on the messages table. Import ids are unique across cases.
KEPT = "import_id NOT IN (SELECT import_id FROM chat_exclusions)"


def ids(con, case_id: int) -> set:
    return {r["import_id"] for r in
            con.execute("SELECT import_id FROM chat_exclusions WHERE case_id = ?", (case_id,)).fetchall()}


def summary(con, case_id: int) -> dict:
    rows = con.execute("SELECT reason FROM chat_exclusions WHERE case_id = ?", (case_id,)).fetchall()
    return {"count": len(rows), "reasons": sorted({r["reason"] for r in rows})}


def router(*, conn, current_user, check_csrf, load_case, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)

    def page(request, user, con, case, status=200, error=None, tick=0):
        chats = con.execute(
            "SELECT i.id, i.chat_name, i.kept, x.reason FROM imports i LEFT JOIN chat_exclusions x "
            "ON x.import_id = i.id WHERE i.case_id = ? ORDER BY i.id", (case["id"],)).fetchall()
        reason = next((c["reason"] for c in chats if c["reason"]), "")
        return render(request, "exclude.html", user, status, case=case, chats=chats, reason=reason, tick=tick,
                      excluded=sum(c["reason"] is not None for c in chats), error=error)

    @routes.get("/cases/{case_id}/exclude")
    def show(request: Request, case_id: int, chat: int = 0, user=User, con=Db):
        case, _ = load_case(con, case_id, user)
        return page(request, user, con, case, tick=chat)

    @routes.post("/cases/{case_id}/exclude")
    def save(request: Request, case_id: int, csrf: str = Form(), chats: list[int] = Form(default=[]),
             reason: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        case, _ = load_case(con, case_id, user)
        have = {r["id"] for r in con.execute("SELECT id FROM imports WHERE case_id = ?", (case_id,)).fetchall()}
        chosen, reason = set(chats), " ".join(reason.split())
        if chosen - have:
            raise HTTPException(404, "No such chat")
        if chosen and not 0 < len(reason) <= 500:
            return page(request, user, con, case, 400, "Give the reason (500 characters at most).")
        if con.execute("SELECT id FROM ai_runs WHERE case_id = ? AND status = 'running'", (case_id,)).fetchone():
            return page(request, user, con, case, 409, "An analysis of this case is running. Stop it or wait.")
        con.execute("DELETE FROM chat_exclusions WHERE case_id = ?", (case_id,))
        for import_id in sorted(chosen):
            con.execute("INSERT INTO chat_exclusions (import_id, case_id, reason, excluded_by, excluded_at) "
                        "VALUES (?,?,?,?,?)", (import_id, case_id, reason, user["username"], audit.now()))
        listed = ",".join(map(str, sorted(chosen))) or "none"
        audit.record(con, user["username"], "chats.excluded", f"{case['case_ref']} chats={listed} {reason}".strip())
        return RedirectResponse(f"/cases/{case_id}/exclude", 303)

    return routes
