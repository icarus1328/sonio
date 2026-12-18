"""Works out the total of an invoice from its lines."""

from dataclasses import dataclass


@dataclass
class Line:
    description: str
    quantity: int
    unit_price: float
    discount_percent: float | None = None


def line_total(line: Line) -> float:
    return line.quantity * line.unit_price * (1 - line.discount_percent / 100)


def invoice_total(lines: list[Line], tax_percent: float = 0.0) -> float:
    net = sum(line_total(line) for line in lines)
    return round(net * (1 + tax_percent / 100), 2)


def summary(lines: list[Line]) -> str:
    longest = max(len(line.description) for line in lines)
    rows = [f"{line.description.ljust(longest)}  {line_total(line):>8.2f}" for line in lines]
    return "\n".join([*rows, f"{'Total'.ljust(longest)}  {invoice_total(lines):>8.2f}"])
