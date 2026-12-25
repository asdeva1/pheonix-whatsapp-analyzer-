"""Hash-chained, append-only audit log.

Detects edits and gaps. Someone with write access to the database could rebuild the
whole chain, so copy the latest hash somewhere outside the server (e.g. into reports).
"""
import hashlib
import json
from datetime import datetime, timezone

from . import db

GENESIS = "0" * 64


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(prev: str, ts: str, actor: str, action: str, detail: str) -> str:
    return hashlib.sha256(json.dumps([prev, ts, actor, action, detail]).encode()).hexdigest()


def record(con, actor: str, action: str, detail: str = "") -> None:
    db.lock(con)  # stop two writers sharing a previous hash
    row = con.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (row["seq"] + 1, row["hash"]) if row else (1, GENESIS)
    ts = now()
    con.execute(
        "INSERT INTO audit (seq, ts, actor, action, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
        (seq, ts, actor, action, detail, prev, _digest(prev, ts, actor, action, detail)),
    )


def verify(con) -> bool:
    prev, expected_seq = GENESIS, 1
    for r in con.execute("SELECT * FROM audit ORDER BY seq"):
        ok = r["seq"] == expected_seq and r["prev_hash"] == prev and r["hash"] == _digest(
            prev, r["ts"], r["actor"], r["action"], r["detail"])
        if not ok:
            return False
        prev, expected_seq = r["hash"], expected_seq + 1
    return True
