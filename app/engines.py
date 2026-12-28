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
