"""Online payment with a stand-in gateway. Synthetic data only."""
import hashlib
import hmac
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import payments
from app.cli import create_user
from app.main import create_app
from test_app import PASSWORD, count, csrf, database  # noqa: F401
from test_credits import NEW, TEMP, balance

KEY = "synthetic-signing-key"


class Gateway:
    webhook_key = KEY

    def __init__(self):
        self.sessions, self.answer = [], {}

    def create_session(self, amount, description, return_url):
        self.sessions.append((amount, description, return_url))
        sid = f"SES{len(self.sessions)}"
        self.answer[sid] = {"status": "created", "amount": amount, "payment_id": ""}
        return sid, f"https://pay.example/{sid}"

    def status(self, session_id):
        return self.answer[session_id]

    def pay(self, sid, **over):
        self.answer[sid] |= {"status": "succeeded", "payment_id": "PAY-" + sid} | over


@pytest.fixture
def shop(database):  # noqa: F811
    create_user(database, "owner", PASSWORD)
    gateway = Gateway()
    app = create_app(database, pay=gateway)

    def browser(name=None, password=None):
        c = TestClient(app, base_url="https://testserver")
        c.database = database
        if name:
            c.post("/login", data={"username": name, "password": password})
        return c

    owner = browser("owner", PASSWORD)
    owner.post("/platform", data={"csrf": csrf(owner), "name": "North Police", "username": "north",
                                  "full_name": "", "password": TEMP})
    north = browser("north", TEMP)
    north.post("/account/password", data={"csrf": csrf(north), "current": TEMP, "password": NEW, "repeat": NEW})
    return owner, north, gateway, browser


def buy(c, **data):
    return c.post("/credits/pay", data={"csrf": csrf(c), "amount": "200", "accept": "yes"} | data)


def hook(c, sid, key=KEY):
    body = json.dumps({"event_type": "payment.succeeded",
                       "event_object": {"payment": {"payments_session_id": sid}}}).encode()
    mark = hmac.new(key.encode(), b"123." + body, hashlib.sha256).hexdigest()
    return c.post("/pay/webhook", content=body, headers={"X-Zoho-Webhook-Signature": f"t=123,v={mark}"})


def test_1000_credits_cost_236_and_arrive_only_after_payment(shop):
    owner, north, gateway, _ = shop
    page = buy(north)
    assert page.status_code == 200 and "https://pay.example/SES1" in page.text
    assert gateway.sessions[0][0] == "236.00" and balance(north) == 0
    waiting = north.get("/credits/orders/1").text
    assert "waiting to receive it" in waiting and balance(north) == 0
    gateway.pay("SES1")
    done = north.get("/credits/orders/1").text
    for step in ("Payment done", "Payment received", "Credits added"):
        assert step in done
    assert "zoho" not in done.lower() and balance(north) == 1000
    north.get("/credits/orders/1")
    assert balance(north) == 1000, "added once"


def test_a_signed_notice_adds_the_credits_and_a_repeat_adds_nothing(shop):
    owner, north, gateway, browser = shop
    buy(north)
    gateway.pay("SES1")
    nobody = browser()
    assert hook(nobody, "SES1", key="wrong").status_code == 403 and balance(north) == 0
    assert hook(nobody, "SES1").status_code == 200 and balance(north) == 1000
    assert hook(nobody, "SES1").status_code == 200 and balance(north) == 1000


def test_a_notice_alone_is_not_believed(shop):
    owner, north, gateway, browser = shop
    buy(north)
    assert hook(browser(), "SES1").status_code == 200 and balance(north) == 0


def test_a_wrong_amount_is_held_for_review(shop):
    owner, north, gateway, _ = shop
    buy(north)
    gateway.pay("SES1", amount="1.00")
    north.get("/credits/orders/1")
    assert balance(north) == 0
    assert "1 payment to review" in owner.get("/platform/credits").text


def test_one_payment_cannot_pay_two_orders(shop):
    owner, north, gateway, _ = shop
    buy(north)
    buy(north)
    gateway.pay("SES1")
    gateway.pay("SES2", payment_id="PAY-SES1")
    north.get("/credits/orders/1")
    north.get("/credits/orders/2")
    assert balance(north) == 1000


def test_nobody_else_sees_the_order_and_returning_works_signed_out(shop):
    owner, north, gateway, browser = shop
    buy(north)
    assert owner.get("/credits/orders/1").status_code == 404
    back = browser().get("/pay/return/1", follow_redirects=False)
    assert back.status_code == 200 and "/credits/orders/1" in back.text


def test_packs_cost_the_same_per_credit_and_bad_amounts_are_refused(shop):
    owner, north, gateway, _ = shop
    buy(north, amount="", pack="1")
    assert gateway.sessions[0][0] == "590.00"
    gateway.pay("SES1")
    north.get("/credits/orders/1")
    assert balance(north) == 2500
    assert buy(north, amount="199").status_code == 400 and len(gateway.sessions) == 1


def test_nothing_is_started_without_accepting_the_terms(shop):
    owner, north, gateway, _ = shop
    assert buy(north, accept="").status_code == 400 and gateway.sessions == []


def test_the_signature_check_refuses_nonsense():
    for header in ("", "t=1", "v=abc", "t=1,v=é"):
        assert not payments.signed(KEY, header, b"{}")
    assert not payments.signed("", "t=1,v=x", b"{}")
