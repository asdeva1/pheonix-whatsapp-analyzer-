"""python -m app.cli create-user NAME    (password is prompted, never passed as an argument)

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


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "create-user":
        sys.exit(__doc__)
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    made = create_user(Database.from_env(), sys.argv[2], first)
    print("User created" if made else "That user already exists")
