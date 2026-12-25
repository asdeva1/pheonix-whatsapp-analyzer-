"""Synthetic data only."""
import io
import zipfile

import pytest

from app import parser
from test_app import CASE, client, consent, count, csrf, database, login, make_case  # noqa: F401

ANDROID = """31/08/2026, 09:00 - Sample Vendor: before the range
14/10/2026, 10:02 - Messages and calls are end-to-end encrypted.
14/10/2026, 10:02 - Sample Vendor: Sharing the revised quotation today.
14/10/2026, 10:04 - Sample Person: Send it before
the committee meets.
14/10/2026, 10:09 - Sample Vendor: <Media omitted>
14/10/2026, 10:11 - Sample Vendor: This message was deleted
14/10/2026, 10:15 - Sample Person: Noted 100% <This message was edited>
"""
IPHONE = ("\u200e[14/10/26, 10:02:11\u202fPM] Sample Vendor: hello\n"
          "[14/10/26, 12:00:05\u202fAM] Sample Person: \u200eimage omitted\n")


def test_android_export():
    messages, order = parser.parse(ANDROID)
    assert order == "dmy"
    assert [m.kind for m in messages] == ["text", "system", "text", "text", "media", "deleted", "text+edited"]
    assert messages[3].body == "Send it before\nthe committee meets."
    assert messages[6].body == "Noted 100%"


def test_iphone_export_with_invisible_marks_and_12_hour_time():
    messages, _ = parser.parse(IPHONE)
    assert [m.sent_at for m in messages] == ["2026-10-14 22:02:11", "2026-10-14 00:00:05"]
    assert messages[1].kind == "media"


def test_month_first_dates_are_detected():
    assert parser.parse("10/14/26, 9:00 AM - A: x\n")[0][0].sent_at == "2026-10-14 09:00:00"


@pytest.mark.parametrize("text,order", [("01/02/2026, 09:00 - A: x", "auto"),
                                        ("14/10/2026, 09:00 - A: x", "mdy"),
                                        ("31/02/2026, 09:00 - A: x", "dmy"),
                                        ("not a chat", "auto")])
def test_unclear_or_wrong_files_are_refused(text, order):
    with pytest.raises(parser.ParseError):
        parser.parse(text, order)


def ready(client, with_consent=True):
    login(client)
    url = make_case(client).headers["location"]
    if with_consent:
        consent(client, url)
    return url


def upload(client, url, content=ANDROID.encode(), name="chat.txt", **over):
    data = {"csrf": csrf(client), "chat_name": "Sample group", "in_scope": "yes"} | over
    return client.post(url + "/imports", data=data, files={"export_file": (name, content)},
                       follow_redirects=False)


def test_import_needs_consent(client):
    url = ready(client, with_consent=False)
    assert upload(client, url).status_code == 409
    assert count(client, "messages") == 0


def test_only_messages_in_the_consented_range_are_stored(client):
    url = ready(client)
    assert upload(client, url).status_code == 303
    assert count(client, "messages") == 6
    text = client.get(url + "/messages").text
    assert "before the range" not in text and "MSG-000001" in text
    assert "6 / 7" in text and "HASH MISMATCH" not in text


def test_zip_export_is_read(client):
    url = ready(client)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("_chat.txt", ANDROID)
    assert upload(client, url, buffer.getvalue(), "chat.zip").status_code == 303


@pytest.mark.parametrize("over", [{"in_scope": ""}, {"chat_name": " "}, {"content": b"\xff\xfe\x00"},
                                  {"content": b"01/01/2020, 09:00 - A: old", "date_order": "dmy"},
                                  {"content": b"PKbroken"}])
def test_bad_imports_store_nothing(client, over):
    url = ready(client)
    assert upload(client, url, **over).status_code == 400
    assert count(client, "imports") == 0


def test_same_file_cannot_be_imported_twice(client):
    url = ready(client)
    upload(client, url)
    assert upload(client, url).status_code == 400
    assert count(client, "messages") == 6


def test_search_is_literal_and_case_insensitive(client):
    url = ready(client)
    upload(client, url)
    assert "1 message<" in client.get(url + "/messages?q=QUOTATION").text
    assert "1 message<" in client.get(url + "/messages?q=100%25").text
    assert "0 messages<" in client.get(url + "/messages?q=_").text
    assert "messages.searched" in client.get("/audit").text


def test_message_text_is_escaped_and_tampering_is_flagged(client):
    url = ready(client)
    upload(client, url, b"14/10/2026, 10:00 - A: <script>x</script>")
    assert "<script>x" not in client.get(url + "/messages").text
    with client.database.connect() as con:
        con.execute("UPDATE messages SET body = 'changed'")
    assert "HASH MISMATCH" in client.get(url + "/messages").text
