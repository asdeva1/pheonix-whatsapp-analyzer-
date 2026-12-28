"""Password hashing and server-side sessions."""
import hashlib
import hmac
import secrets
import time

IDLE_SECONDS = 30 * 60
REMEMBER_SECONDS = 30 * 86400   # "Remember for 30 days": counted from sign-in, however much it is used
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
MIN_PASSWORD = 12


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, key = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(got.hex(), key)


DUMMY_HASH = hash_password("unused-password-for-timing")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(con, user_id: int, remember: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    con.execute("INSERT INTO sessions (token_hash, user_id, csrf, last_seen, remember_until) VALUES (?,?,?,?,?)",
                (token_hash(token), user_id, secrets.token_urlsafe(32), now, now + REMEMBER_SECONDS if remember else 0))
    return token


def load_session(con, token: str | None):
    if not token:
        return None
    row = con.execute(
        "SELECT s.*, u.username, u.role, u.full_name, u.must_change, "
        "u.org_id, u.platform, o.name AS org_name FROM sessions s JOIN users u ON u.id = s.user_id "
        "JOIN organisations o ON o.id = u.org_id WHERE token_hash = ? AND u.active = 1 AND o.active = 1", (token_hash(token),)).fetchone()
    if not row:
        return None
    now, until = time.time(), row["remember_until"]
    if now > until if until else now - row["last_seen"] > IDLE_SECONDS:
        con.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
        return None
    con.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?",
                (time.time(), row["token_hash"]))
    return row
