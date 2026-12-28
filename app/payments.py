"""Online payment through Zoho Payments' hosted page. The gateway is never named on a screen.

Credits are added only when the gateway itself, asked directly by this server, says the order was paid with
the right amount. Neither the browser coming back nor a notice sent to us is believed on its own.
Sandbox (no real money) is the default; live payments need ZOHO_API_BASE set on purpose.
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from . import audit, credits, db

SANDBOX = "https://paymentssandbox.zoho.in/api/v1"
TOKEN_URL = "https://accounts.zoho.in/oauth/v2/token"


class PaymentError(RuntimeError):
    pass


def signed(key: str, header: str, body: bytes) -> bool:
    """The header reads t=<time>,v=<HMAC-SHA256 of "time.body">."""
    parts = dict(p.strip().split("=", 1) for p in header.split(",") if "=" in p)
    if not (key and parts.get("t") and parts.get("v")):
        return False
    wanted = hmac.new(key.encode(), parts["t"].encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(wanted.encode(), "".join(parts["v"].split()).encode())


class Gateway:
    def __init__(self, account_id, client_id, client_secret, refresh_token, webhook_key, base=SANDBOX,
                 token_url=TOKEN_URL):
        self.account_id, self.base, self.webhook_key, self.token_url = account_id, base.rstrip("/"), webhook_key, token_url
        self._refresh = {"client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token,
                         "grant_type": "refresh_token"}
        self._token, self._until = "", 0.0

    @classmethod
    def from_env(cls):
        """None until every value is set, so the app offers no online payment."""
        names = ("ZOHO_ACCOUNT_ID", "ZOHO_CLIENT_ID", "ZOHO_CLIENT_SECRET", "ZOHO_REFRESH_TOKEN", "ZOHO_WEBHOOK_KEY")
        values = [os.environ.get(n, "").strip() for n in names]
        return cls(*values, base=os.environ.get("ZOHO_API_BASE") or SANDBOX) if all(values) else None

    @property
    def test_mode(self) -> bool:
        return "sandbox" in self.base

    def _send(self, request):
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return json.loads(reply.read())
        except (urllib.error.URLError, TimeoutError, ValueError) as problem:
            raise PaymentError("The payment service did not answer.") from problem

    def _call(self, path, body=None):
        if time.time() >= self._until:
            got = self._send(urllib.request.Request(self.token_url,
                                                    data=urllib.parse.urlencode(self._refresh).encode()))
            if not got.get("access_token"):
                raise PaymentError("The payment service refused this server's keys.")
            self._token, self._until = got["access_token"], time.time() + int(got.get("expires_in", 3600)) - 60
        url = f"{self.base}/{path}?{urllib.parse.urlencode({'account_id': self.account_id})}"
        headers = {"Authorization": f"Zoho-oauthtoken {self._token}", "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        session = self._send(urllib.request.Request(url, data=data, headers=headers)).get("payments_session")
        if not session:
            raise PaymentError("The payment service did not answer.")
        return session

    def create_session(self, amount: str, description: str, return_url: str):
        """(session id, address of the payment page)."""
        got = self._call("paymentsessions", {
            "amount": float(amount), "currency": "INR", "description": description,
            "configurations": {"hosted_page_parameters": {"success_url": return_url, "failure_url": return_url,
                                                          "description": description}}})
        page = self.base.removesuffix("/api/v1") + "/hostedcheckout/" + urllib.parse.quote(got["access_key"], safe="")
        return got["payments_session_id"], page

    def status(self, session_id: str) -> dict:
        got = self._call("paymentsessions/" + urllib.parse.quote(session_id, safe=""))
        paid = next((p for p in got.get("payments") or [] if p.get("status") == "succeeded"), {})
        return {"status": got.get("status", ""), "amount": got.get("amount", ""),
                "payment_id": str(paid.get("payment_id", ""))}


def rupees(paise: int) -> str:
    return f"{paise // 100}.{paise % 100:02d}"


def check(con, gateway, order_id: int):
    """Asks the gateway about an unfinished order and adds its credits once. Returns the order as it now is."""
    def read():
        return con.execute("SELECT * FROM payment_orders WHERE id = ?", (order_id,)).fetchone()

    order = read()
    if not gateway or order["method"] != "online" or order["status"] not in ("created", "failed"):
        return order
    try:
        answer = gateway.status(order["session_id"])
    except PaymentError:
        return order
    db.lock(con)   # the person's page and the gateway's notice can arrive together
    order = read()
    if order["status"] not in ("created", "failed"):
        return order
    if answer["status"] != "succeeded":
        state = "failed" if answer["status"] == "failed" else "created"
        if state != order["status"]:
            con.execute("UPDATE payment_orders SET status = ? WHERE id = ?", (state, order_id))
        return read()
    try:
        right = Decimal(str(answer["amount"])) * 100 == order["total_paise"]
    except InvalidOperation:
        right = False
    payment = answer["payment_id"]
    reused = con.execute("SELECT 1 AS x FROM payment_orders WHERE payment_id = ?", (payment,)).fetchone()
    name = con.execute("SELECT username FROM users WHERE id = ?", (order["user_id"],)).fetchone()["username"]
    if not (right and payment and not reused):
        con.execute("UPDATE payment_orders SET status = 'review', reference = ? WHERE id = ?",
                    (f"paid {answer['amount']} as {payment or 'no payment id'}"[:100], order_id))
        audit.record(con, name, "payment.needs_review", f"order={order_id}")
        return read()
    con.execute("UPDATE payment_orders SET status = 'paid', payment_id = ?, paid_at = ? WHERE id = ?",
                (payment, audit.now(), order_id))
    credits.add(con, order["user_id"], order["credits"], 0, f"Paid online · ₹{rupees(order['total_paise'])}",
                f"order:{order_id}", name)
    audit.record(con, name, "payment.received", f"order={order_id} credits={order['credits']} {payment}")
    return read()


def address(request: Request) -> str:
    return os.environ.get("PHOENIX_URL", "").rstrip("/") or "https://" + request.headers.get("host", "")


def add_routes(routes, *, gateway, conn, current_user, check_csrf, render) -> None:
    Db = Depends(conn, scope="function")
    User = Depends(current_user)

    @routes.post("/credits/pay")
    def pay(request: Request, csrf: str = Form(), pack: str = Form(""), amount: str = Form(""),
            accept: str = Form(""), user=User, con=Db):
        check_csrf(user, csrf)
        if not gateway or not credits.charged(con, user["org_id"]):
            raise HTTPException(404, "Online payment is not available")
        picked = routes.chosen(pack, amount)
        if isinstance(picked, str):
            return routes.credits_page(request, user, con, 400, picked)
        if accept != "yes":
            return routes.credits_page(request, user, con, 400, "Accept the Terms of Use and Refund Policy first.")
        price, bought = picked
        paise = price * (100 + credits.GST)
        order = con.execute(
            "INSERT INTO payment_orders (user_id, org_id, rupees, total_paise, credits, method, status, created_at, "
            "made_by) VALUES (?,?,?,?,?,'online','created',?,?) RETURNING id",
            (user["user_id"], user["org_id"], price, paise, bought, audit.now(), user["username"])
        ).fetchall()[0]["id"]
        audit.record(con, user["username"], "payment.started", f"order={order} ₹{rupees(paise)} terms accepted")
        con.commit()   # the gateway call can take a while; do not hold a transaction open
        try:
            session, page = gateway.create_session(rupees(paise), f"{bought} Phoenix credits, order {order}",
                                                   f"{address(request)}/pay/return/{order}")
        except PaymentError as problem:
            con.execute("UPDATE payment_orders SET status = 'failed' WHERE id = ?", (order,))
            return routes.credits_page(request, user, con, 502, f"{problem} Nothing was charged. Try again.")
        con.execute("UPDATE payment_orders SET session_id = ? WHERE id = ?", (session, order))
        # A link and a refresh, because this site's forms may only send to this site.
        return render(request, "pay.html", user, go=page)

    @routes.get("/pay/return/{order_id}")
    def back(request: Request, order_id: int):
        # Coming back from another site the sign-in cookie is not sent, so this page moves on from here.
        return render(request, "pay_return.html", to=f"/credits/orders/{order_id}")

    def mine(con, order_id, user):
        order = con.execute("SELECT * FROM payment_orders WHERE id = ? AND user_id = ?",
                            (order_id, user["user_id"])).fetchone()
        if not order:
            raise HTTPException(404, "No such order")
        return order

    @routes.get("/credits/orders/{order_id}")
    def result(request: Request, order_id: int, user=User, con=Db):
        mine(con, order_id, user)
        order = check(con, gateway, order_id)
        before = con.execute(
            "SELECT COALESCE(SUM(amount), 0) AS n FROM credit_ledger WHERE user_id = ? AND id < "
            "(SELECT id FROM credit_ledger WHERE ref = ?)", (user["user_id"], f"order:{order_id}")).fetchone()["n"]
        if order["status"] == "paid":   # the menu was drawn before the credits arrived
            user = user | {"balance": credits.balance(con, user["user_id"])}
        return render(request, "pay_result.html", user, order=order, total=rupees(order["total_paise"]),
                      before=int(before))

    @routes.get("/credits/orders/{order_id}/receipt")
    def receipt(request: Request, order_id: int, user=User, con=Db):
        order = mine(con, order_id, user)
        if order["status"] != "paid":
            raise HTTPException(404, "No receipt yet")
        return render(request, "receipt.html", user, order=order, total=rupees(order["total_paise"]),
                      tax=rupees(order["total_paise"] - order["rupees"] * 100), gst=credits.GST)

    @routes.post("/pay/webhook")
    async def notice(request: Request):
        body = await request.body()
        if not gateway or not signed(gateway.webhook_key, request.headers.get("x-zoho-webhook-signature", ""), body):
            return PlainTextResponse("Refused", 403)
        try:
            session = str(json.loads(body)["event_object"]["payment"]["payments_session_id"])
        except (ValueError, KeyError, TypeError):
            return PlainTextResponse("Ignored")
        await run_in_threadpool(settle_session, session)
        return PlainTextResponse("OK")

    def settle_session(session):
        for con in conn():
            row = con.execute("SELECT id FROM payment_orders WHERE session_id = ? AND method = 'online'",
                              (session,)).fetchone()
            if row:
                check(con, gateway, row["id"])
