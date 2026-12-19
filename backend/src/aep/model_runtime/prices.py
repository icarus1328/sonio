"""What model calls cost, in US dollars for a million tokens. Local models cost nothing.

These are list prices of 3 November 2026 and can be out of date: the developer can set the prices of a model in
Neural Core, and those count first. Input that a provider reads from its cache costs a fraction, and input that it
writes to the cache costs a little more; where a provider reports both, the cost is worked out with them.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float  # for input that was read from the cache of the provider
    cache_write: float  # for input that was written to it


@dataclass(frozen=True)
class Usage:
    """What one or more calls of one model used. `prompt` is all input, including what was cached."""

    model_ref: str
    cloud: bool
    prompt: int
    completion: int
    cache_read: int = 0
    cache_write: int = 0
    price: Price | None = None  # what the developer set for this model


def _anthropic(input_: float, output: float, read: float | None = None) -> Price:
    """Writing to the cache for five minutes costs 1.25 times the input; reading a tenth unless it is named."""
    return Price(input_, output, input_ * 0.1 if read is None else read, input_ * 1.25)


PRICES: dict[str, Price] = {
    "claude-fable-5-2": _anthropic(8, 40, 0.20),
    "claude-fable-5-1": _anthropic(10, 50, 0.25),
    "claude-fable-5": _anthropic(10, 50),
    "claude-opus-5-5": _anthropic(4, 20, 0.20),
    "claude-opus-5": _anthropic(5, 25),
    "claude-opus-4-8": _anthropic(5, 25),
    "claude-opus-4-7": _anthropic(5, 25),
    "claude-opus-4-6": _anthropic(5, 25),
    "claude-sonnet-5-5": _anthropic(2, 10, 0.10),
    "claude-sonnet-5": _anthropic(2, 10),
    "claude-sonnet-4-6": _anthropic(3, 15),
    "claude-haiku-5-5": _anthropic(0.1, 0.5),
    "claude-haiku-4-5": _anthropic(1, 5),
}
_FREE = Price(0.0, 0.0, 0.0, 0.0)


def list_price(model_ref: str) -> Price | None:
    known = [name for name in PRICES if model_ref.startswith(name)]
    return PRICES[max(known, key=len)] if known else None


def price_of(model_ref: str, cloud: bool, own: Price | None = None) -> Price | None:
    """The price of a model: what the developer set, else the list price. Nothing for a model on this computer, and
    None for a cloud model whose price is not known."""
    if not cloud:
        return _FREE
    return own or list_price(model_ref)


def priced(model_ref: str, own: tuple[float | None, float | None, float | None, float | None]) -> Price | None:
    """The price of a cloud model with what the developer set for it, as (input, output, cache read, cache write).
    Each value that they left open is the list price. Where there is none, cached input counts as input."""
    base = list_price(model_ref)
    input_ = own[0] if own[0] is not None else base.input if base else None
    output = own[1] if own[1] is not None else base.output if base else None
    if input_ is None or output is None:
        return None
    read = own[2] if own[2] is not None else base.cache_read if base else input_
    write = own[3] if own[3] is not None else base.cache_write if base else input_
    return Price(input_, output, read, write)


def cost_of(used: list[Usage]) -> tuple[float, list[str]]:
    """The cost of model calls, and the models without a price."""
    total, unknown = 0.0, []
    for use in used:
        price = price_of(use.model_ref, use.cloud, use.price)
        if price is None:
            unknown.append(use.model_ref)
            continue
        plain = max(use.prompt - use.cache_read - use.cache_write, 0)
        total += (
            plain * price.input
            + use.cache_read * price.cache_read
            + use.cache_write * price.cache_write
            + use.completion * price.output
        ) / 1_000_000
    return total, sorted(set(unknown))
