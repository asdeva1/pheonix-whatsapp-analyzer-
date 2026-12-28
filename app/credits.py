"""Prepaid credits. Every agency except the one that runs the service pays for cases and Claude work.

Monthly plan credits are used first and end with the month; bought credits stay.
"""
import math

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db

PLANS = {"payg": ("Pay as you go", 0, 0), "examiner": ("Examiner", 499, 300), "team": ("Team", 3999, 3000)}
PACKS = [(500, 500), (2000, 2200), (5000, 5750), (20000, 24000)]   # rupees, credits
CASE = 200
QUICK = 10
FULL = 40          # for each 5,000 messages
DEEP_REPORT = 60
QUICK_UP_TO = 1000
MIN_TOPUP, MAX_TOPUP = 500, 1_000_000


def price(mode: str, messages: int) -> int:
    if mode == "quick":
        return QUICK
    return FULL * max(1, math.ceil(messages / 5000))


def charged(con, org_id: int) -> bool:
    return not con.execute("SELECT 1 AS x FROM users WHERE platform = 1 AND org_id = ?", (org_id,)).fetchone()


def add(con, org_id, amount, included, what, ref="", by="") -> None:
    con.execute("INSERT INTO credit_ledger (org_id, amount, included, what, ref, made_by, made_at) "
                "VALUES (?,?,?,?,?,?,?)", (org_id, amount, included, what, ref, by, audit.now()))


def total(con, org_id, included=None) -> int:
    sql, params = "SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE org_id = ?", [org_id]
    if included is not None:
        sql, params = sql + " AND included = ?", params + [included]
    return int(con.execute(sql, params).fetchone()["n"])


def renew(con, org_id) -> None:
    month = audit.now()[:7]
    row = con.execute("SELECT plan, granted_month FROM organisations WHERE id = ?", (org_id,)).fetchone()
    if row["granted_month"] == month:
        return
    db.lock(con)
    row = con.execute("SELECT plan, granted_month FROM organisations WHERE id = ?", (org_id,)).fetchone()
    if row["granted_month"] == month:
        return
    left, grant = total(con, org_id, 1), PLANS[row["plan"]][2]
    if left > 0:
        add(con, org_id, -left, 1, "Unused monthly credits ended")
    if grant:
        add(con, org_id, grant, 1, "Monthly credits")
    con.execute("UPDATE organisations SET granted_month = ? WHERE id = ?", (month, org_id))


def give_back(con, org_id, ref: str, what: str) -> None:
    """Returns what was taken under this reference, once."""
    if con.execute("SELECT 1 AS x FROM credit_ledger WHERE org_id = ? AND ref = ? AND amount > 0",
                   (org_id, ref)).fetchone():
        return
    for row in con.execute("SELECT amount, included FROM credit_ledger WHERE org_id = ? AND ref = ? "
                           "AND amount < 0", (org_id, ref)).fetchall():
        add(con, org_id, -row["amount"], row["included"], what, ref)


def settle(con, org_id) -> None:
    """An analysis that read nothing is not paid for, however it ended."""
    sql = (
        "SELECT DISTINCT l.ref FROM credit_ledger l JOIN ai_runs r ON l.ref = 'run:' || r.id "
        "WHERE l.org_id = ? AND l.amount < 0 AND r.status IN ('failed', 'interrupted', 'stopped') "
        "AND r.done <= r.failed AND NOT EXISTS "
        "(SELECT 1 FROM credit_ledger b WHERE b.ref = l.ref AND b.amount > 0)")
    if not con.execute(sql, (org_id,)).fetchone():
        return
    db.lock(con)   # two pages opened together must not return the same credits twice
    for row in con.execute(sql, (org_id,)).fetchall():
        give_back(con, org_id, row["ref"], "Analysis did not run, returned")


def balance(con, org_id) -> int:
    renew(con, org_id)
    settle(con, org_id)
    return total(con, org_id)


def short(con, org_id, needed: int) -> str:
    """Why this cannot be paid for, or an empty string."""
    if not charged(con, org_id):
        return ""
    have = balance(con, org_id)
    return "" if have >= needed else (f"This needs {needed:,} credits and your agency has {have:,}. "
                                      "An admin can add credits on the Credits page.")


def charge(con, org_id, amount: int, what: str, ref: str, by: str) -> bool:
    if not charged(con, org_id):
        return True
    db.lock(con)   # two requests must not spend the same credits
    if balance(con, org_id) < amount:
        return False
    monthly = min(amount, max(0, total(con, org_id, 1)))
    if monthly:
        add(con, org_id, -monthly, 1, what, ref, by)
    if amount - monthly:
        add(con, org_id, monthly - amount, 0, what, ref, by)
    return True


def by_month(con, org_id, months=6) -> list:
    """(month, credits used) for the latest months, oldest first. Returned credits are taken off."""
    year, month = int(audit.now()[:4]), int(audit.now()[5:7])
    wanted = [f"{year + (month - 1 - back) // 12:04d}-{(month - 1 - back) % 12 + 1:02d}"
              for back in range(months - 1, -1, -1)]
    rows = con.execute("SELECT substr(made_at, 1, 7) AS m, SUM(amount) AS n FROM credit_ledger WHERE org_id = ? "
                       "AND ref <> '' AND ref NOT LIKE 'topup:%' GROUP BY substr(made_at, 1, 7)", (org_id,)).fetchall()
    used = {r["m"]: max(0, -int(r["n"])) for r in rows}
    return [(m, used.get(m, 0)) for m in wanted]


def paid_for(con, org_id) -> dict:
    """Rupees paid for each requested top-up, by the reference in the ledger."""
    return {f"topup:{r['id']}": r["rupees"] for r in con.execute(
        "SELECT id, rupees FROM topup_requests WHERE org_id = ? AND done_by <> ''", (org_id,)).fetchall()}


def used_this_month(con, org_id) -> int:
    return -int(con.execute("SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE org_id = ? "
                            "AND ref <> '' AND ref NOT LIKE 'topup:%' AND made_at >= ?",
                            (org_id, audit.now()[:7])).fetchone()["n"])


def router(*, conn, current_user, admin_user, owner_user, check_csrf, render) -> APIRouter:
    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    Admin = Depends(admin_user)
    Owner = Depends(owner_user)

    def agency(con, org_id):
        row = con.execute("SELECT id, name FROM organisations WHERE id = ?", (org_id,)).fetchone()
        if not row or not charged(con, org_id):
            raise HTTPException(404, "No such agency")
        return row

    @routes.get("/credits")
    def page(request: Request, user=User, con=Db):
        return credits_page(request, user, con)

    def credits_page(request, user, con, status=200, error=None):
        org = user["org_id"]
        pays = charged(con, org)
        data = {"pays": pays, "packs": PACKS, "prices": {"case": CASE, "quick": QUICK, "full": FULL,
                                                         "deep": DEEP_REPORT, "upto": QUICK_UP_TO}}
        if pays:
            have = balance(con, org)
            plan = PLANS[con.execute("SELECT plan FROM organisations WHERE id = ?", (org,)).fetchone()["plan"]]
            paid, year, bought, rupees = paid_for(con, org), audit.now()[:4], 0, 0
            for row in con.execute("SELECT amount, ref FROM credit_ledger WHERE org_id = ? AND amount > 0 "
                                   "AND ref LIKE 'topup:%' AND made_at >= ?", (org, year)).fetchall():
                bought, rupees = bought + row["amount"], rupees + paid.get(row["ref"], 0)
            rows, running = [], have
            for row in con.execute("SELECT * FROM credit_ledger WHERE org_id = ? ORDER BY id DESC LIMIT 100",
                                   (org,)).fetchall():
                rows.append(dict(row) | {"after": running, "paid": paid.get(row["ref"])})
                running -= row["amount"]
            data |= {"balance": have, "plan": plan, "used": used_this_month(con, org), "rows": rows, "bought": bought, "rupees": rupees,
                     "waiting": con.execute("SELECT * FROM topup_requests WHERE org_id = ? AND done_by = '' "
                                            "ORDER BY id", (org,)).fetchall()}
        return render(request, "credits.html", user, status, error=error, **data)

    @routes.post("/credits/request")
    def ask(request: Request, csrf: str = Form(), pack: str = Form(""), amount: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        if not charged(con, user["org_id"]):
            raise HTTPException(404, "No such pack")
        own = amount.strip().replace(",", "")
        if own:   # an amount of their own buys one credit for each rupee
            if not (own.isascii() and own.isdigit() and len(own) <= 7 and MIN_TOPUP <= int(own) <= MAX_TOPUP):
                return credits_page(request, user, con, 400,
                                    f"Enter a whole amount from ₹{MIN_TOPUP:,} to ₹{MAX_TOPUP:,}.")
            rupees = bought = int(own)
        elif pack in [str(i) for i in range(len(PACKS))]:
            rupees, bought = PACKS[int(pack)]
        else:
            raise HTTPException(404, "No such pack")
        db.lock(con)
        if not con.execute("SELECT id FROM topup_requests WHERE org_id = ? AND done_by = ''",
                           (user["org_id"],)).fetchone():   # one waiting request at a time
            con.execute("INSERT INTO topup_requests (org_id, rupees, credits, asked_by, asked_at) "
                        "VALUES (?,?,?,?,?)", (user["org_id"], rupees, bought, user["username"], audit.now()))
            audit.record(con, user["username"], "credits.requested", f"{bought} for ₹{rupees}")
        return RedirectResponse("/credits", 303)

    @routes.post("/platform/{org_id}/plan")
    def set_plan(org_id: int, csrf: str = Form(), plan: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        row = agency(con, org_id)
        if plan not in PLANS:
            raise HTTPException(404, "No such plan")
        if plan != con.execute("SELECT plan FROM organisations WHERE id = ?", (org_id,)).fetchone()["plan"]:
            db.lock(con)
            con.execute("UPDATE organisations SET plan = ?, granted_month = '' WHERE id = ?", (plan, org_id))
            renew(con, org_id)
            audit.record(con, user["username"], "credits.plan", f"{row['name']} {plan}")
        return RedirectResponse("/platform", 303)

    @routes.post("/platform/{org_id}/credits")
    def top_up(org_id: int, csrf: str = Form(), amount: int = Form(alias="credits"), note: str = Form(""),
               user=Owner, con=Db):
        check_csrf(user, csrf)
        row = agency(con, org_id)
        if not 0 < amount <= 1_000_000:
            raise HTTPException(400, "Add between 1 and 1,000,000 credits")
        db.lock(con)
        note = " ".join(note.split())[:200]
        add(con, org_id, amount, 0, f"Top-up {note}".strip(), "topup:manual", user["username"])
        audit.record(con, user["username"], "credits.added", f"{row['name']} {amount} {note}".strip())
        return RedirectResponse("/platform", 303)

    @routes.post("/platform/requests/{request_id}")
    def grant(request_id: int, csrf: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        db.lock(con)
        row = con.execute("UPDATE topup_requests SET done_by = ? WHERE id = ? AND done_by = '' "
                          "RETURNING org_id, rupees, credits", (user["username"], request_id)).fetchall()
        if not row:
            raise HTTPException(404, "No such request")
        row = row[0]
        add(con, row["org_id"], row["credits"], 0, f"Top-up ₹{row['rupees']:,}", f"topup:{request_id}",
            user["username"])
        audit.record(con, user["username"], "credits.added", f"request={request_id} {row['credits']}")
        return RedirectResponse("/platform", 303)

    return routes
