"""python -m app.cli list-users
python -m app.cli create-user NAME
python -m app.cli reset-password NAME
python -m app.cli make-admin NAME
python -m app.cli owner-email EMAIL
Passwords are prompted for, never passed as arguments.

Uses DATABASE_URL if set, otherwise the local database.
"""
import getpass
import sys

from . import audit, security
from .db import Database


def create_user(database: Database, username: str, password: str, actor: str = "cli",
                role: str | None = None, full_name: str = "", must_change: bool = False, org_id: int = 1) -> bool:
    """role None: admin for the very first account, examiner after that."""
    if len(password) < security.MIN_PASSWORD:
        raise ValueError(f"password must be at least {security.MIN_PASSWORD} characters")
    database.init()
    with database.connect() as con:
        first = not con.execute("SELECT id FROM users LIMIT 1").fetchone()
        role = role or ("admin" if first else "examiner")
        if con.execute("SELECT id FROM users WHERE email = ?", (username.lower(),)).fetchone():
            return False
        added = con.execute(
            "INSERT INTO users (username, pw_hash, role, full_name, must_change, org_id, platform) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (username, security.hash_password(password), role, full_name, int(must_change), org_id,
             int(first and role == "admin"))).fetchone()
        if added:
            audit.record(con, actor, "user.created", username)
    return bool(added)


def set_owner_email(database: Database, email: str) -> bool:
    """Lets the service owner sign in with their email. The username and password stay as they are."""
    email = email.strip().lower()
    database.init()
    with database.connect() as con:
        owner = con.execute("SELECT id, username FROM users WHERE platform = 1 ORDER BY id LIMIT 1").fetchone()
        if not owner or "@" not in email or con.execute(
                "SELECT id FROM users WHERE (LOWER(username) = ? OR email = ?) AND id <> ?",
                (email, email, owner["id"])).fetchone():
            return False
        con.execute("UPDATE users SET email = ? WHERE id = ?", (email, owner["id"]))
        audit.record(con, "cli", "user.email_set", owner["username"])
    return True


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


def make_admin(database: Database, username: str) -> bool:
    database.init()
    with database.connect() as con:
        changed = con.execute("UPDATE users SET role = 'admin', active = 1 WHERE username = ? RETURNING id",
                              (username,)).fetchone()
        if changed:
            audit.record(con, "cli", "user.made_admin", username)
    return bool(changed)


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
    elif len(args) == 2 and args[0] == "owner-email":
        print("Done" if set_owner_email(database, args[1]) else "That email cannot be used")
    elif len(args) == 2 and args[0] == "make-admin":
        print("Done" if make_admin(database, args[1]) else "No such user")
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
