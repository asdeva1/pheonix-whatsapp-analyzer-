"""Parser for WhatsApp "Export chat" text files (Android and iPhone layouts).

Times are kept exactly as written in the file: the export carries no time zone.
"""
import re
from dataclasses import dataclass
from datetime import datetime

# Direction and spacing marks that WhatsApp puts around dates and names
INVISIBLE = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\ufeff"), None) | {
    ord("\u202f"): " ", ord("\u00a0"): " "}
HEADER = re.compile(
    r"^(?:\[(?P<d1>\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}), (?P<t1>\d{1,2}:\d{2}(?::\d{2})?(?: ?[APap]\.?[Mm]\.?)?)\] "
    r"|(?P<d2>\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}), (?P<t2>\d{1,2}:\d{2}(?::\d{2})?(?: ?[APap]\.?[Mm]\.?)?) - )"
    r"(?P<rest>.*)$")
EDITED = "<This message was edited>"
DELETED = {"This message was deleted", "This message was deleted.", "You deleted this message",
           "You deleted this message."}
MEDIA = re.compile(r"^(<Media omitted>|(image|video|audio|sticker|GIF|document) omitted"
                   r"|<attached: .+>|.+ \(file attached\))", re.IGNORECASE)


class ParseError(ValueError):
    pass


@dataclass
class Message:
    sent_at: str  # YYYY-MM-DD HH:MM:SS, as written by the phone
    sender: str   # empty for system notices
    body: str
    kind: str     # text, media, deleted, system; "+edited" is appended when marked


def _date_order(dates: list[str], chosen: str) -> str:
    parts = [[int(x) for x in re.split(r"[/.-]", d)] for d in dates]
    day_first = any(p[0] > 12 for p in parts)
    month_first = any(p[1] > 12 for p in parts)
    if day_first and month_first:
        raise ParseError("The dates in this file mix day-first and month-first formats.")
    found = "dmy" if day_first else "mdy" if month_first else None
    if chosen == "auto":
        if not found:
            raise ParseError("Cannot tell day from month in this file. Choose the date order.")
        return found
    if found and found != chosen:
        raise ParseError("The chosen date order does not fit the dates in this file.")
    return chosen


def _timestamp(date_text: str, time_text: str, order: str) -> str:
    a, b, year = (int(x) for x in re.split(r"[/.-]", date_text))
    day, month = (a, b) if order == "dmy" else (b, a)
    year += 2000 if year < 100 else 0
    clean = time_text.upper().replace(".", "").replace(" ", "")
    half = clean[-2:] if clean[-2:] in ("AM", "PM") else ""
    numbers = [int(x) for x in clean.removesuffix(half).split(":")]
    hour, minute, second = numbers + [0] * (3 - len(numbers))
    if half:
        hour = hour % 12 + (12 if half == "PM" else 0)
    try:
        return datetime(year, month, day, hour, minute, second).isoformat(" ")
    except ValueError:
        raise ParseError(f"Invalid date or time: {date_text} {time_text}")


def parse(text: str, date_order: str = "auto") -> tuple[list[Message], str]:
    """Returns the messages and the date order used."""
    entries = []  # [date, time, first line, more lines]
    for line in text.replace("\r\n", "\n").split("\n"):
        match = HEADER.match(line.translate(INVISIBLE))
        if match:
            entries.append([match["d1"] or match["d2"], match["t1"] or match["t2"], match["rest"], []])
        elif entries:
            entries[-1][3].append(line)
    if not entries:
        raise ParseError("No messages found. Upload the file made by WhatsApp's Export chat.")
    order = _date_order([e[0] for e in entries], date_order)
    messages = []
    for date_text, time_text, first, more in entries:
        sender, colon, body = first.partition(": ")
        if not colon:
            sender, body = "", first
        body = "\n".join([body, *more]).rstrip("\n")
        plain = body.translate(INVISIBLE).strip()
        edited = plain.endswith(EDITED)
        if edited:
            body = plain = plain.removesuffix(EDITED).strip()
        kind = ("system" if not sender else "deleted" if plain in DELETED
                else "media" if MEDIA.match(plain) else "text")
        messages.append(Message(_timestamp(date_text, time_text, order), sender, body,
                                kind + ("+edited" if edited else "")))
    return messages, order
