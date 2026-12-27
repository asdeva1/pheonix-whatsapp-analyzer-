"""python -m app.idle   Exits 0 when it is safe to restart, 1 with the reason when it is not."""
import sys
import time

from .db import Database

QUIET_SECONDS = 15 * 60


def busy(database: Database) -> str:
    """Why a restart would interrupt someone, or "" if it would not."""
    with database.connect() as con:
        if con.execute("SELECT id FROM ai_runs WHERE status IN ('running', 'queued') LIMIT 1").fetchone():
            return "an analysis is running or waiting"
        if con.execute("SELECT case_id FROM copy_jobs WHERE state = 'running' AND updated_at > ? LIMIT 1",
                       (time.time() - QUIET_SECONDS,)).fetchone():
            return "files are being copied from a phone"
        if con.execute("SELECT user_id FROM sessions WHERE last_seen > ? LIMIT 1",
                       (time.time() - QUIET_SECONDS,)).fetchone():
            return "someone is signed in and working"
    return ""


if __name__ == "__main__":
    sys.exit(busy(Database.from_env()) or 0)
