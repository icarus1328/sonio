"""Turns the stock into lines of text."""


def as_lines(items: dict[str, int]) -> list[str]:
    return [f"{name}: {amount}" for name, amount in sorted(items.items())]
