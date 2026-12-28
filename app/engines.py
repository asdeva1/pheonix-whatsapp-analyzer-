"""The names people see for the AI engines. The exact model stays in the database and the audit log."""
import re


def label(model: str) -> str:
    name = (model or "").lower()
    if not name.startswith("claude"):
        return "Phoenix Local" if name else ""
    return "Phoenix Core" if "haiku" in name else "Phoenix Deep"


def clean(message: str) -> str:
    """An error text without supplier or model names."""
    message = re.sub(r"claude-[\w.-]+", "the engine", message or "")
    return message.replace("Claude", "The AI engine").replace("Anthropic", "the AI service")


# What a form sends for an engine, so the page source names no supplier.
KEYS = {"claude": "core", "claude_deep": "deep"}
INTERNAL = {public: internal for internal, public in KEYS.items()}


def key(engine: str) -> str:
    return KEYS.get(engine, engine)


def shown(text: str) -> str:
    """An audit log entry as it appears on screen. The stored entry, and its hash, stay as written."""
    text = re.sub(r"(?<=model=)\S+", lambda m: label(m.group()), text or "")
    return text.replace("report.sonnet", "report.deep")
