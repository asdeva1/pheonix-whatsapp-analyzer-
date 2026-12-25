"""python -m app.cli create-user NAME    (password is prompted, never passed as an argument)"""
import getpass
import os
import sys
from pathlib import Path

from . import audit, db, security


def create_user(data_dir: Path, username: str, password: str) -> None:
    if len(password) < security.MIN_PASSWORD:
        raise ValueError(f"password must be at least {security.MIN_PASSWORD} characters")
    db.init(data_dir)
    with db.connect(data_dir) as con:
        con.execute("INSERT INTO users (username, pw_hash) VALUES (?,?)",
                    (username, security.hash_password(password)))
        audit.record(con, "cli", "user.created", username)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "create-user":
        sys.exit(__doc__)
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    create_user(Path(os.environ.get("PHOENIX_DATA", "data")), sys.argv[2], first)
    print("User created")
