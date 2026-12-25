"""python -m app.cli list-users
python -m app.cli create-user NAME
python -m app.cli reset-password NAME
Passwords are prompted for, never passed as arguments.

Uses DATABASE_URL if set, otherwise the local database.
"""
import getpass
import sys

from . import audit, security
from .db import Database


def create_user(database: Database, username: str, password: str, actor: str = "cli") -> bool:
    if len(password) < security.MIN_PASSWORD:
        raise ValueError(f"password must be at least {security.MIN_PASSWORD} characters")
    database.init()
    with database.connect() as con:
        added = con.execute(
            "INSERT INTO users (username, pw_hash) VALUES (?,?) ON CONFLICT DO NOTHING RETURNING id",
            (username, security.hash_password(password))).fetchone()
        if added:
            audit.record(con, actor, "user.created", username)
    return bool(added)


def list_users(database: Database) -> list[str]:
    database.init()
    with database.connect() as con:
        return [row["username"] for row in con.execute("SELECT username FROM users ORDER BY id").fetchall()]


def reset_password(database: Database, username: str, password: str) -> bool:
    """Sets a new password, clears any lock and signs the user out everywhere."""
    if len(password) < security.MIN_PASSWORD:
        raise ValueError(f"password must be at least {security.MIN_PASSWORD} characters")
    database.init()
    with database.connect() as con:
        user = con.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if not user:
            return False
        con.execute("UPDATE users SET pw_hash = ?, failed = 0, locked_until = 0 WHERE id = ?",
                    (security.hash_password(password), user["id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
        audit.record(con, "cli", "user.password_reset", username)
    return True


def ask_password() -> str:
    first = getpass.getpass(f"New password ({security.MIN_PASSWORD}+ characters, not shown): ")
    if len(first) < security.MIN_PASSWORD:
        sys.exit(f"Password must be at least {security.MIN_PASSWORD} characters")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    return first


def main(args: list[str]) -> None:
    database = Database.from_env()
    if args == ["list-users"]:
        print("\n".join(list_users(database)) or "No users yet")
    elif len(args) == 2 and args[0] == "create-user":
        made = create_user(database, args[1], ask_password())
        print("User created" if made else "That user already exists")
    elif len(args) == 2 and args[0] == "reset-password":
        if args[1] not in list_users(database):
            sys.exit("No such user. See: python -m app.cli list-users")
        reset_password(database, args[1], ask_password())
        print("Password changed")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
