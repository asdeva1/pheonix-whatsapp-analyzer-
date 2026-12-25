"""What an analysis will roughly cost, worked out on this server before anything is sent.

List prices in US dollars per million tokens (platform.claude.com, checked December 2026).
"""
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2.00, 10.00)}


def estimate(model: str, text_bytes: int, parts: int, files: int = 0, answer: int = 1500) -> float | None:
    if model not in PRICES:
        return None
    price_in, price_out = PRICES[model]
    tokens_in = text_bytes / 3 + 300 * parts + 1600 * files   # 3 bytes a token is on the safe side
    return (tokens_in * price_in + answer * parts * price_out) / 1_000_000


def shown(usd: float | None) -> str:
    if usd is None:
        return "not known for this model"
    return "under $0.01" if usd < 0.01 else f"about ${usd:.2f}"
