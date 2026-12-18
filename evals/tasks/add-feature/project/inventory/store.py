"""Keeps the stock of a small shop in a JSON file."""

import json
from pathlib import Path


class Store:
    def __init__(self, path: str) -> None:
        self._path = Path(path)

    def items(self) -> dict[str, int]:
        return json.loads(self._path.read_text("utf-8")) if self._path.exists() else {}

    def add(self, name: str, amount: int) -> int:
        if amount <= 0:
            raise ValueError("amount must be positive")
        items = self.items()
        items[name] = items.get(name, 0) + amount
        self._path.write_text(json.dumps(items), "utf-8")
        return items[name]
