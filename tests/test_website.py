"""The public website and asking for a demo. Synthetic data only."""
from fastapi.testclient import TestClient

from app.main import create_app
from test_app import PASSWORD, client, count, csrf, database, login  # noqa: F401
from test_saas import site  # noqa: F401

ASK = {"name": "Sample Officer", "designation": "Inspector", "agency": "Sample Cyber Crime Unit",
       "email": "officer@example.gov.in", "phone": "9999999999", "city": "Sample City", "message": "For trials"}


def visitor(client):  # noqa: F811
    c = TestClient(client.app, base_url="https://testserver")
    c.database = client.database
    return c


def test_visitors_see_the_website_and_users_see_their_home(client):  # noqa: F811
    page = visitor(client).get("/")
    assert page.status_code == 200 and "law enforcement" in page.text.lower()
    assert 'action="/demo"' in page.text and 'href="/login"' in page.text
    login(client)
    assert 'action="/demo"' not in client.get("/").text


def test_a_demo_request_is_saved_once(client):  # noqa: F811
    c = visitor(client)
    for _ in range(2):
        reply = c.post("/demo", data=ASK)
        assert reply.status_code == 200 and "We have your request" in reply.text
    assert count(client, "demo_requests") == 1


def test_bad_and_automated_requests_are_not_saved(client):  # noqa: F811
    c = visitor(client)
    for over in ({"name": " "}, {"email": "not-an-address"}, {"phone": "12"}, {"message": "x" * 2001}):
        reply = c.post("/demo", data=ASK | over)
        assert reply.status_code == 400, over
    assert c.post("/demo", data=ASK | {"website": "http://spam.invalid"}).status_code == 200
    assert count(client, "demo_requests") == 0


def test_the_form_cannot_be_flooded(client):  # noqa: F811
    c = visitor(client)
    codes = [c.post("/demo", data=ASK | {"email": f"a{n}@example.gov.in"}).status_code for n in range(35)]
    assert codes[-1] == 429 and count(client, "demo_requests") == 30


def test_only_the_service_owner_reads_the_requests(site):  # noqa: F811
    north = site.agency("North Police", "north")
    visitor(site.owner_client).post("/demo", data=ASK)
    page = site.owner.get("/platform").text
    assert "officer@example.gov.in" in page and "Sample Cyber Crime Unit" in page
    assert north.get("/platform").status_code == 403
    assert north.post("/platform/demo/1", data={"csrf": csrf(north)}).status_code == 403
    site.owner.post("/platform/demo/1", data={"csrf": csrf(site.owner)})
    assert "Contacted by owner" in site.owner.get("/platform").text
