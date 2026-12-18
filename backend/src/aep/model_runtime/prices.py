"""What model calls cost, in US dollars for a million tokens, as (input, output). Local models cost nothing.

These are list prices of 3 November 2026 and can be out of date. Input that is read from the cache of a provider is
cheaper than this, so a cost that is worked out from here is an upper bound.
"""

PRICES: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8, 40),
    "claude-fable-5-1": (10, 50),
    "claude-fable-5": (10, 50),
    "claude-opus-5-5": (4, 20),
    "claude-opus-5": (5, 25),
    "claude-opus-4-8": (5, 25),
    "claude-opus-4-7": (5, 25),
    "claude-opus-4-6": (5, 25),
    "claude-sonnet-5-5": (2, 10),
    "claude-sonnet-5": (2, 10),
    "claude-sonnet-4-6": (3, 15),
    "claude-haiku-5-5": (0.1, 0.5),
    "claude-haiku-4-5": (1, 5),
}


def price_of(model_ref: str, cloud: bool) -> tuple[float, float] | None:
    """The price of a model, (0, 0) for one on this computer, and None for a cloud model whose price is not known."""
    if not cloud:
        return 0.0, 0.0
    known = [name for name in PRICES if model_ref.startswith(name)]
    return PRICES[max(known, key=len)] if known else None


def cost_of(runs: list[tuple[str, bool, int, int]]) -> tuple[float, list[str]]:
    """The cost of model calls given as (model, cloud, input tokens, output tokens), and models without a price."""
    total, unknown = 0.0, []
    for model_ref, cloud, prompt, completion in runs:
        price = price_of(model_ref, cloud)
        if price is None:
            unknown.append(model_ref)
        else:
            total += (prompt * price[0] + completion * price[1]) / 1_000_000
    return total, sorted(set(unknown))
