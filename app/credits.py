"""Prepaid credits. In every agency except the one that runs the service, each person pays for their own cases
and Claude work, and only that person can spend what they bought.

Monthly plan credits are used first and end with the month; bought credits stay. Every ledger entry carries a
hash of the one before it, and the database refuses to change or delete entries. Someone with full access to
the server could still rebuild the chain, so this shows tampering only against a copy kept somewhere else.
"""
import hashlib
import json
import math

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import audit, db

GENESIS = "0" * 64
GST = 18   # percent, added to the price when money is paid

PLANS = {"payg": ("Pay as you go", 0, 0), "examiner": ("Examiner", 499, 300), "team": ("Team", 3999, 3000)}
RATE = 5   # credits for each rupee: 1,000 credits cost ₹200 before GST
PACKS = [(rupees, rupees * RATE) for rupees in (200, 500, 2000, 5000)]   # rupees, credits
QUICK = 10
FULL = 40          # for each 5,000 messages
DEEP_REPORT = 150
FILES_PER_CREDIT = 10   # photos and PDFs an analysis reads: 10 credits for every 100
QUICK_UP_TO = 1000
MIN_TOPUP, MAX_TOPUP = 200, 1_000_000


def price(mode: str, messages: int, files: int = 0) -> int:
    base = QUICK if mode == "quick" else FULL * max(1, math.ceil(messages / 5000))
    return base + math.ceil(files / FILES_PER_CREDIT)


def charged(con, org_id: int) -> bool:
    return not con.execute("SELECT 1 AS x FROM users WHERE platform = 1 AND org_id = ?", (org_id,)).fetchone()


def pack_credits(rupees: int) -> int:
    return rupees * RATE


def _digest(prev, user_id, org_id, amount, included, what, ref, by, at) -> str:
    return hashlib.sha256(json.dumps([prev, user_id, org_id, amount, included, what, ref, by, at]).encode()).hexdigest()


def add(con, user_id, amount, included, what, ref="", by="") -> None:
    db.lock(con)   # two writers must not follow the same entry
    org = con.execute("SELECT org_id FROM users WHERE id = ?", (user_id,)).fetchone()["org_id"]
    last = con.execute("SELECT hash FROM credit_ledger ORDER BY id DESC LIMIT 1").fetchone()
    prev, at = last["hash"] if last else GENESIS, audit.now()
    con.execute("INSERT INTO credit_ledger (user_id, org_id, amount, included, what, ref, made_by, made_at, "
                "prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (user_id, org, amount, included, what, ref, by, at, prev,
                 _digest(prev, user_id, org, amount, included, what, ref, by, at)))


def verify(con) -> bool:
    prev = GENESIS
    for r in con.execute("SELECT * FROM credit_ledger ORDER BY id").fetchall():
        if r["prev_hash"] != prev or r["hash"] != _digest(
                prev, r["user_id"], r["org_id"], r["amount"], r["included"], r["what"], r["ref"], r["made_by"],
                r["made_at"]):
            return False
        prev = r["hash"]
    return True


def migrate(con) -> None:
    """Once: balances an agency held together move to its oldest admin, and old entries are sealed."""
    db.lock(con)
    if con.execute("SELECT 1 AS x FROM settings WHERE name = 'wallet_moved'").fetchone():
        return
    holders = {}
    for r in con.execute("SELECT id, org_id FROM users ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, id"
                         ).fetchall():
        holders.setdefault(r["org_id"], r["id"])
    prev = GENESIS
    for r in con.execute("SELECT * FROM credit_ledger ORDER BY id").fetchall():
        if r["hash"]:
            prev = r["hash"]
            continue
        holder = holders.get(r["org_id"], 0)
        digest = _digest(prev, holder, r["org_id"], r["amount"], r["included"], r["what"], r["ref"], r["made_by"],
                         r["made_at"])
        con.execute("UPDATE credit_ledger SET user_id = ?, prev_hash = ?, hash = ? WHERE id = ?",
                    (holder, prev, digest, r["id"]))
        prev = digest
    for r in con.execute("SELECT id, plan, granted_month FROM organisations WHERE plan <> 'payg'").fetchall():
        if r["id"] in holders:
            con.execute("UPDATE users SET plan = ?, granted_month = ? WHERE id = ?",
                        (r["plan"], r["granted_month"], holders[r["id"]]))
    con.execute("UPDATE topup_requests SET user_id = COALESCE((SELECT id FROM users u WHERE u.username = "
                "topup_requests.asked_by), 0) WHERE user_id = 0")
    con.execute("INSERT INTO settings (name, value) VALUES ('wallet_moved', ?)", (audit.now(),))


def total(con, user_id, included=None) -> int:
    sql, params = "SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE user_id = ?", [user_id]
    if included is not None:
        sql, params = sql + " AND included = ?", params + [included]
    return int(con.execute(sql, params).fetchone()["n"])


def renew(con, user_id) -> None:
    month = audit.now()[:7]
    row = con.execute("SELECT plan, granted_month FROM users WHERE id = ?", (user_id,)).fetchone()
    if row["granted_month"] == month:
        return
    db.lock(con)
    row = con.execute("SELECT plan, granted_month FROM users WHERE id = ?", (user_id,)).fetchone()
    if row["granted_month"] == month:
        return
    left, grant = total(con, user_id, 1), PLANS[row["plan"]][2]
    if left > 0:
        add(con, user_id, -left, 1, "Unused monthly credits ended")
    if grant:
        add(con, user_id, grant, 1, "Monthly credits")
    con.execute("UPDATE users SET granted_month = ? WHERE id = ?", (month, user_id))


def give_back(con, ref: str, what: str) -> None:
    """Returns what was taken under this reference, once, to whoever paid it."""
    if con.execute("SELECT 1 AS x FROM credit_ledger WHERE ref = ? AND amount > 0", (ref,)).fetchone():
        return
    for row in con.execute("SELECT user_id, amount, included FROM credit_ledger WHERE ref = ? AND amount < 0",
                           (ref,)).fetchall():
        add(con, row["user_id"], -row["amount"], row["included"], what, ref)


def settle(con, user_id) -> None:
    """An analysis that read nothing is not paid for, however it ended."""
    sql = (
        "SELECT DISTINCT l.ref FROM credit_ledger l JOIN ai_runs r ON l.ref = 'run:' || r.id "
        "WHERE l.user_id = ? AND l.amount < 0 AND r.status IN ('failed', 'interrupted', 'stopped') "
        "AND r.done <= r.failed AND NOT EXISTS "
        "(SELECT 1 FROM credit_ledger b WHERE b.ref = l.ref AND b.amount > 0)")
    if not con.execute(sql, (user_id,)).fetchone():
        return
    db.lock(con)   # two pages opened together must not return the same credits twice
    for row in con.execute(sql, (user_id,)).fetchall():
        give_back(con, row["ref"], "Analysis did not run, returned")


def balance(con, user_id) -> int:
    renew(con, user_id)
    settle(con, user_id)
    return total(con, user_id)


def short(con, org_id, user_id, needed: int) -> str:
    """Why this cannot be paid for, or an empty string."""
    if not charged(con, org_id):
        return ""
    have = balance(con, user_id)
    return "" if have >= needed else (f"This needs {needed:,} credits and you have {have:,}. "
                                      "Add credits on the Credits page.")


def charge(con, org_id, user_id, amount: int, what: str, ref: str, by: str) -> bool:
    if not charged(con, org_id):
        return True
    db.lock(con)   # two requests must not spend the same credits
    if balance(con, user_id) < amount:
        return False
    monthly = min(amount, max(0, total(con, user_id, 1)))
    if monthly:
        add(con, user_id, -monthly, 1, what, ref, by)
    if amount - monthly:
        add(con, user_id, monthly - amount, 0, what, ref, by)
    return True


def received(con, user_id, rupees: int, credits: int, reference: str, by: str) -> int:
    """Money that reached Smartclues outside the app (bank transfer or UPI), credited to one person."""
    db.lock(con)
    org = con.execute("SELECT org_id FROM users WHERE id = ?", (user_id,)).fetchone()["org_id"]
    order = con.execute(
        "INSERT INTO payment_orders (user_id, org_id, rupees, total_paise, credits, method, reference, status, "
        "created_at, paid_at, made_by) VALUES (?,?,?,?,?,'bank',?,'paid',?,?,?) RETURNING id",
        (user_id, org, rupees, rupees * (100 + GST), credits, reference, audit.now(), audit.now(), by)
    ).fetchall()[0]["id"]
    add(con, user_id, credits, 0, f"Top-up · {reference}", f"order:{order}", by)
    return order


USED = "ref <> '' AND ref NOT LIKE 'topup:%' AND ref NOT LIKE 'order:%'"


def by_month(con, user_id, months=6) -> list:
    """(month, credits used) for the latest months, oldest first. Returned credits are taken off."""
    year, month = int(audit.now()[:4]), int(audit.now()[5:7])
    wanted = [f"{year + (month - 1 - back) // 12:04d}-{(month - 1 - back) % 12 + 1:02d}"
              for back in range(months - 1, -1, -1)]
    rows = con.execute(f"SELECT substr(made_at, 1, 7) AS m, SUM(amount) AS n FROM credit_ledger WHERE user_id = ? "
                       f"AND {USED} GROUP BY substr(made_at, 1, 7)", (user_id,)).fetchall()
    used = {r["m"]: max(0, -int(r["n"])) for r in rows}
    return [(m, used.get(m, 0)) for m in wanted]


def paid_for(con, user_id) -> dict:
    """Rupees (before GST) paid for each purchase, by the reference in the ledger."""
    paid = {f"order:{r['id']}": r["rupees"] for r in con.execute(
        "SELECT id, rupees FROM payment_orders WHERE user_id = ? AND status = 'paid'", (user_id,)).fetchall()}
    return paid | {f"topup:{r['id']}": r["rupees"] for r in con.execute(   # entries from before online payment
        "SELECT id, rupees FROM topup_requests WHERE user_id = ? AND done_by <> ''", (user_id,)).fetchall()}


def used_this_month(con, user_id) -> int:
    return -int(con.execute(f"SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE user_id = ? "
                            f"AND {USED} AND made_at >= ?", (user_id, audit.now()[:7])).fetchone()["n"])


def history(con, user_id) -> list:
    """The latest entries, newest first, each with the balance after it."""
    paid, rows, running = paid_for(con, user_id), [], total(con, user_id)
    for row in con.execute("SELECT * FROM credit_ledger WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                           (user_id,)).fetchall():
        rows.append(dict(row) | {"after": running, "paid": paid.get(row["ref"])})
        running -= row["amount"]
    return rows


def router(*, conn, current_user, owner_user, check_csrf, render, gateway=None) -> APIRouter:
    """gateway: online payment, or None while it is not set up."""
    from . import payments   # payments builds on this module

    routes = APIRouter()
    Db = Depends(conn, scope="function")
    User = Depends(current_user)
    Owner = Depends(owner_user)

    def person(con, user_id):
        row = con.execute("SELECT u.id, u.username, u.full_name, u.org_id, u.plan, o.name AS agency FROM users u "
                          "JOIN organisations o ON o.id = u.org_id WHERE u.id = ?", (user_id,)).fetchone()
        if not row or not charged(con, row["org_id"]):
            raise HTTPException(404, "No such user")
        return row

    @routes.get("/credits")
    def page(request: Request, user=User, con=Db):
        return credits_page(request, user, con)

    def credits_page(request, user, con, status=200, error=None):
        me = user["user_id"]
        pays = charged(con, user["org_id"])
        data = {"pays": pays, "online": bool(gateway), "test_mode": bool(gateway) and getattr(gateway, "test_mode", False), "packs": PACKS, "rate": RATE, "gst": GST, "minimum": MIN_TOPUP,
                "prices": {"quick": QUICK, "full": FULL, "deep": DEEP_REPORT, "upto": QUICK_UP_TO}}
        if pays:
            have = balance(con, me)
            plan = PLANS[con.execute("SELECT plan FROM users WHERE id = ?", (me,)).fetchone()["plan"]]
            data |= {"balance": have, "plan": plan, "used": used_this_month(con, me), "rows": history(con, me),
                     "waiting": con.execute("SELECT * FROM topup_requests WHERE user_id = ? AND done_by = '' "
                                            "ORDER BY id", (me,)).fetchall()}
        return render(request, "credits.html", user, status, error=error, **data)

    def chosen(pack: str, amount: str):
        """(rupees, credits) for a pack or an amount of the person's own, or a sentence saying what is wrong."""
        own = amount.strip().replace(",", "")
        if own:
            if not (own.isascii() and own.isdigit() and len(own) <= 7 and MIN_TOPUP <= int(own) <= MAX_TOPUP):
                return f"Enter a whole amount from ₹{MIN_TOPUP:,} to ₹{MAX_TOPUP:,}."
            return int(own), pack_credits(int(own))
        if pack in [str(i) for i in range(len(PACKS))]:
            return PACKS[int(pack)]
        raise HTTPException(404, "No such pack")

    routes.chosen, routes.credits_page = chosen, credits_page

    @routes.post("/credits/request")
    def ask(request: Request, csrf: str = Form(), pack: str = Form(""), amount: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        if not charged(con, user["org_id"]):
            raise HTTPException(404, "No such pack")
        picked = chosen(pack, amount)
        if isinstance(picked, str):
            return credits_page(request, user, con, 400, picked)
        rupees, bought = picked
        db.lock(con)
        if not con.execute("SELECT id FROM topup_requests WHERE user_id = ? AND done_by = ''",
                           (user["user_id"],)).fetchone():   # one waiting request at a time
            con.execute("INSERT INTO topup_requests (org_id, user_id, rupees, credits, asked_by, asked_at) "
                        "VALUES (?,?,?,?,?,?)",
                        (user["org_id"], user["user_id"], rupees, bought, user["username"], audit.now()))
            audit.record(con, user["username"], "credits.requested", f"{bought} for ₹{rupees}")
        return RedirectResponse("/credits", 303)

    def overview(request, user, con):
        people = []
        for row in con.execute("SELECT u.id, u.username, u.full_name, u.plan, o.name AS agency FROM users u "
                               "JOIN organisations o ON o.id = u.org_id WHERE o.id NOT IN "
                               "(SELECT org_id FROM users WHERE platform = 1) ORDER BY o.name, u.username").fetchall():
            bought = con.execute("SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE user_id = ? "
                                 "AND (ref LIKE 'order:%' OR ref LIKE 'topup:%')", (row["id"],)).fetchone()["n"]
            last = con.execute("SELECT MAX(paid_at) AS at FROM payment_orders WHERE user_id = ? AND status = 'paid'",
                               (row["id"],)).fetchone()["at"]
            people.append(dict(row) | {"balance": balance(con, row["id"]), "bought": int(bought),
                                       "used": used_this_month(con, row["id"]), "last": last})
        sold = con.execute("SELECT COALESCE(SUM(credits), 0) AS n FROM payment_orders WHERE status = 'paid'"
                           ).fetchone()["n"]
        credited = con.execute("SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE ref LIKE 'order:%'"
                               ).fetchone()["n"]
        return render(request, "wallets.html", user, people=people, intact=verify(con),
                      sold=int(sold), credited=int(credited),
                      review=con.execute("SELECT p.*, u.username FROM payment_orders p JOIN users u ON "
                                         "u.id = p.user_id WHERE p.status = 'review' ORDER BY p.id").fetchall(),
                      wanted=con.execute("SELECT t.*, u.username, o.name FROM topup_requests t JOIN users u ON "
                                         "u.id = t.user_id JOIN organisations o ON o.id = t.org_id "
                                         "WHERE t.done_by = '' ORDER BY t.id").fetchall())

    @routes.get("/platform/credits")
    def wallets(request: Request, user=Owner, con=Db):
        return overview(request, user, con)

    def one(request, user, con, who, status=200, error=None):
        return render(request, "wallet.html", user, status, error=error, who=who, balance=balance(con, who["id"]),
                      rows=history(con, who["id"]), plans=PLANS)

    @routes.get("/platform/users/{user_id}/credits")
    def wallet(request: Request, user_id: int, user=Owner, con=Db):
        return one(request, user, con, person(con, user_id))

    @routes.post("/platform/users/{user_id}/transfer")
    def transfer(request: Request, user_id: int, csrf: str = Form(), rupees: int = Form(),
                 reference: str = Form(""), user=Owner, con=Db):
        check_csrf(user, csrf)
        who = person(con, user_id)
        reference = " ".join(reference.split())[:100]
        if not 0 < rupees <= MAX_TOPUP:
            return one(request, user, con, who, 400, f"Enter an amount from ₹1 to ₹{MAX_TOPUP:,}.")
        if not reference:
            return one(request, user, con, who, 400, "Enter the bank or UPI reference of the payment.")
        db.lock(con)
        if con.execute("SELECT 1 AS x FROM payment_orders WHERE method = 'bank' AND reference = ?",
                       (reference,)).fetchone():
            return one(request, user, con, who, 400, "That payment reference has already been credited.")
        received(con, user_id, rupees, pack_credits(rupees), reference, user["username"])
        audit.record(con, user["username"], "credits.added", f"{who['username']} ₹{rupees} {reference}")
        return RedirectResponse(f"/platform/users/{user_id}/credits", 303)

    @routes.post("/platform/users/{user_id}/plan")
    def set_plan(user_id: int, csrf: str = Form(), plan: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        who = person(con, user_id)
        if plan not in PLANS:
            raise HTTPException(404, "No such plan")
        if plan != who["plan"]:
            db.lock(con)
            con.execute("UPDATE users SET plan = ?, granted_month = '' WHERE id = ?", (plan, user_id))
            renew(con, user_id)
            audit.record(con, user["username"], "credits.plan", f"{who['username']} {plan}")
        return RedirectResponse(f"/platform/users/{user_id}/credits", 303)

    @routes.post("/platform/requests/{request_id}")
    def grant(request_id: int, csrf: str = Form(), user=Owner, con=Db):
        check_csrf(user, csrf)
        db.lock(con)
        row = con.execute("UPDATE topup_requests SET done_by = ? WHERE id = ? AND done_by = '' AND user_id > 0 "
                          "RETURNING user_id, rupees, credits", (user["username"], request_id)).fetchall()
        if not row:
            raise HTTPException(404, "No such request")
        row = row[0]
        received(con, row["user_id"], row["rupees"], row["credits"], f"request {request_id}", user["username"])
        audit.record(con, user["username"], "credits.added", f"request={request_id} {row['credits']}")
        return RedirectResponse("/platform/credits", 303)

    payments.add_routes(routes, gateway=gateway, conn=conn, current_user=current_user, check_csrf=check_csrf,
                        render=render)
    return routes
