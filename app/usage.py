"""What each person has used this calendar month (UTC): the analysis limit and paid report upgrades."""
import os

from . import audit


def monthly_limit() -> int:
    """Claude analyses each person may start in a month. 0 means no limit."""
    return max(0, int(os.environ.get("PHOENIX_MONTHLY_LIMIT") or 90))


def sonnet_price() -> str:
    return os.environ.get("PHOENIX_SONNET_PRICE") or "20"


def analyses(con, username: str) -> int:
    """Claude runs started or waiting. A run that ended before anything was read does not count."""
    return con.execute(
        "SELECT COUNT(*) AS n FROM ai_runs WHERE created_by = ? AND created_at >= ? AND engine <> 'local' "
        "AND NOT (done = 0 AND status IN ('failed', 'interrupted', 'stopped'))",
        (username, audit.now()[:7])).fetchone()["n"]


def sonnet_reports(con, username: str) -> int:
    return con.execute("SELECT COUNT(*) AS n FROM audit WHERE action = 'report.sonnet' AND actor = ? "
                       "AND ts >= ?", (username, audit.now()[:7])).fetchone()["n"]
