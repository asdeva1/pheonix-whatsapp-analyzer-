"""Account recovery from the server's command line."""
import pytest

from app import audit
from app.cli import create_user, list_users, reset_password
from test_app import PASSWORD, client, count, database, login  # noqa: F401

NEW = "another-synthetic-pass"


def test_reset_replaces_password_unlocks_and_signs_out(client, database):
    assert login(client).status_code == 303
    for _ in range(5):
        login(client, "wrong-password-here")
    assert reset_password(database, "examiner", NEW) is True
    assert count(client, "sessions") == 0
    assert login(client).status_code == 401
    assert login(client, NEW).status_code == 303
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) AS n FROM audit WHERE action = 'user.password_reset'").fetchone()["n"] == 1
        assert audit.verify(con)


def test_reset_refuses_short_password_and_unknown_user(client, database):
    with pytest.raises(ValueError):
        reset_password(database, "examiner", "short")
    assert reset_password(database, "nobody", NEW) is False
    assert login(client).status_code == 303


def test_list_users(database):
    create_user(database, "examiner", PASSWORD)
    create_user(database, "second", PASSWORD)
    assert list_users(database) == ["examiner", "second"]
