"""Chats left out after copying: not analysed, not reported, not exported, never deleted. Synthetic data only."""
from test_ai import ask, client, loaded, model  # noqa: F401
from test_app import count, csrf, database  # noqa: F401
from test_chats import upload


def exclude(c, url, chats, reason="Outside the consented scope"):
    return c.post(url + "/exclude", data={"csrf": csrf(c), "chats": chats, "reason": reason},
                  follow_redirects=False)


def test_an_excluded_chat_is_not_sent_to_the_model_but_stays_stored(client, model):  # noqa: F811
    url = loaded(client)
    stored = count(client, "messages")
    assert exclude(client, url, [1]).status_code == 303
    response = ask(client, url)
    assert response.status_code == 400 and "no messages" in response.text
    assert model.prompts == [] and count(client, "messages") == stored
    exclude(client, url, [], "")
    assert ask(client, url).status_code == 303 and model.prompts


def test_a_reason_is_needed_and_the_change_is_logged(client):  # noqa: F811
    url = loaded(client)
    assert exclude(client, url, [1], "").status_code == 400
    assert count(client, "chat_exclusions") == 0
    exclude(client, url, [1], "Family chat")
    log = client.get("/audit").text
    assert "chats.excluded" in log and "Family chat" in log
    page = client.get(url + "/exclude").text
    assert "Excluded" in page and "Family chat" in page


def test_an_excluded_chat_leaves_findings_report_and_export(client):  # noqa: F811
    url = loaded(client)
    run = ask(client, url).headers["location"]
    finding = 1
    client.post(f"{url}/ai/findings/{finding}", data={"csrf": csrf(client), "verdict": "confirmed"})
    made = client.post(url + "/chat/1/export", data={"csrf": csrf(client), "readable": "yes"},
                       follow_redirects=False).headers["location"]
    exclude(client, url, [1], "Legal advice")
    shown = client.get(run).text
    assert "Sharing the revised quotation today." not in shown and "excluded chat" in shown
    report = client.get(url + "/report").text
    assert "Sharing the revised quotation today." not in report and "A quotation is shared" not in report
    assert "1 chat was excluded" in report and "Legal advice" in report
    assert client.get(made + "/download").status_code == 409
    assert client.post(url + "/chat/1/export", data={"csrf": csrf(client), "readable": "yes"}).status_code == 409


def test_only_chats_of_this_case_can_be_excluded(client):  # noqa: F811
    url = loaded(client)
    assert exclude(client, url, [999]).status_code == 404
