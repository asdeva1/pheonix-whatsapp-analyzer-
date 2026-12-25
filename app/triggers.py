"""Watch triggers: words flagged in every chat. Matching runs on this server, with no model."""
import re

from markupsafe import Markup, escape

DEFAULTS = [
    {"name": "Money", "active": 1, "words": [
        "₹", "rs.", "rupee", "rupees", "rupaye", "lakh", "crore", "upi", "paytm", "payment", "paisa", "paise",
        "dabbu", "dabbulu", "డబ్బు", "రూపాయ", "లక్ష", "पैसे", "पैसा", "रुपये", "लाख"]},
    {"name": "Secrecy", "active": 1, "words": [
        "delete", "don't tell", "dont tell", "secret", "cheppaku", "evariki cheppoddu", "kisi ko mat",
        "చెప్పకు", "చెప్పొద్దు", "డిలీట్", "मत बताना", "डिलीट"]},
    {"name": "Account numbers", "active": 1, "words": ["#digits"]},
    {"name": "Documents", "active": 0, "words": ["#documents"]},
]


def _pattern(word: str) -> str:
    if word == "#digits":
        return r"(?<!\d)\d{9,18}(?!\d)"
    if word == "#documents":
        return r"^<document omitted>"
    found = re.escape(word)
    # an English word must start a word ("rs." not inside "yours"); Indian scripts take suffixes freely
    return r"(?<![a-z0-9])" + found if word[0].isascii() and word[0].isalnum() else found


def _spans(text: str, rule) -> list[tuple[int, int]]:
    return [m.span() for word in rule["words"]
            for m in re.finditer(_pattern(word), text, re.IGNORECASE)]


def matches(body: str, kind: str, rules) -> list[str]:
    return [r["name"] for r in rules if r["active"] and _spans(body, r)]


def highlight(body: str, kind: str, rules) -> Markup:
    """The message with matches marked. Everything from the message is escaped."""
    spans = sorted((s for r in rules if r["active"] and r["words"] != ["#documents"] for s in _spans(body, r)),
                   key=lambda s: (s[0], -s[1]))          # longest word first
    out, at = Markup(""), 0
    for start, end in spans:
        if start < at:
            continue
        out += escape(body[at:start]) + Markup("<mark>") + escape(body[start:end]) + Markup("</mark>")
        at = end
    return out + escape(body[at:])


def for_case(con, case_id: int) -> list[dict]:
    """The standard triggers, with this case's switches and added words."""
    rules = {r["name"]: dict(r) for r in DEFAULTS}
    for row in con.execute("SELECT name, words, active FROM case_triggers WHERE case_id = ? ORDER BY name",
                           (case_id,)).fetchall():
        rules[row["name"]] = {"name": row["name"], "words": row["words"].split("\n"), "active": row["active"]}
    return list(rules.values())


def save(con, case_id: int, rule, active: int) -> None:
    con.execute("INSERT INTO case_triggers (case_id, name, words, active) VALUES (?,?,?,?) "
                "ON CONFLICT (case_id, name) DO UPDATE SET active = excluded.active",
                (case_id, rule["name"], "\n".join(rule["words"]), active))
