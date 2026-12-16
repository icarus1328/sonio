"""The standard evaluation suite. Every case is judged by executed code or exact comparison, never by a model."""

from dataclasses import dataclass, field

SUITE_VERSION = "2"


@dataclass(frozen=True)
class CodingCase:
    """The model writes one module from a description; hidden checks are then executed."""

    name: str
    prompt: str
    checks: str
    category: str = "coding"


@dataclass(frozen=True)
class AgentCase:
    """The model works on a small repository with tools; hidden checks are then executed."""

    name: str
    category: str
    files: dict[str, str]
    prompt: str
    checks: str
    visible_checks: str = ""
    writable: list[str] = field(default_factory=lambda: ["*.py"])


CODING = [
    CodingCase(
        "merge_intervals",
        "Write solution.py with `merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]`. It returns "
        "the union of closed intervals, sorted by start. Intervals that overlap or share an endpoint are merged. The "
        "input may be unsorted and must not be modified. An interval whose start is greater than its end raises "
        "ValueError.",
        """
from solution import merge_intervals as m
assert m([]) == []
assert m([(5, 7), (1, 3), (2, 4)]) == [(1, 4), (5, 7)]
assert m([(1, 2), (2, 3)]) == [(1, 3)]
assert m([(1, 10), (2, 3)]) == [(1, 10)]
assert m([(1, 2), (3, 4)]) == [(1, 2), (3, 4)]
data = [(3, 4), (1, 2)]; m(data); assert data == [(3, 4), (1, 2)]
try: m([(3, 1)])
except ValueError: pass
else: raise AssertionError("no ValueError")
""",
    ),
    CodingCase(
        "parse_duration",
        "Write solution.py with `parse_duration(text: str) -> int`. It converts durations such as '1h30m', '45s' or "
        "'2d 4h' to seconds. Units are d, h, m and s, in any letter case, each at most once and in the order d, h, m, s. "
        "Spaces between parts are allowed. Anything else, including an empty string or a number without a unit, raises "
        "ValueError.",
        """
from solution import parse_duration as p
assert p('1h30m') == 5400 and p('45s') == 45 and p('2d 4h') == 187200 and p('1D2H3M4S') == 93784 and p('0s') == 0
for bad in ['', '  ', '10', 'h', '1m1h', '1h1h', '1x', '-1h', '1.5h', '1h30']:
    try: p(bad)
    except ValueError: pass
    else: raise AssertionError(bad)
""",
    ),
    CodingCase(
        "expiring_cache",
        "Write solution.py with class `ExpiringCache(capacity: int, ttl: float, clock)`, where clock is a function that "
        "returns the current time in seconds. `put(key, value)` stores a value and `get(key)` returns it, or None if it "
        "is missing or at least ttl seconds have passed since it was put. When a new key would exceed capacity, expired "
        "entries are removed first; if that is not enough, the least recently used entry is removed. Both get and put "
        "count as use. `len(cache)` is the number of entries that have not expired.",
        """
from solution import ExpiringCache
t = [0.0]; c = ExpiringCache(2, 10, lambda: t[0])
c.put('a', 1); c.put('b', 2); assert c.get('a') == 1
c.put('c', 3); assert c.get('b') is None and c.get('a') == 1 and c.get('c') == 3 and len(c) == 2
t[0] = 10; assert c.get('a') is None and len(c) == 0
c.put('x', 1); t[0] = 15; c.put('y', 2); t[0] = 20; assert len(c) == 1
c.get('y'); c.put('z', 3); assert c.get('y') == 2 and c.get('z') == 3
c.put('y', 9); assert c.get('y') == 9 and len(c) == 2
""",
    ),
]

_INVENTORY = {
    "inventory.py": '''"""Stock levels."""


class Inventory:
    def __init__(self) -> None:
        self._stock: dict[str, int] = {}

    def add(self, sku: str, quantity: int) -> None:
        self._stock[sku] = self._stock.get(sku, 0) + quantity

    def remove(self, sku: str, quantity: int) -> None:
        self._stock[sku] = self._stock.get(sku, 0) - quantity

    def level(self, sku: str) -> int:
        return self._stock.get(sku, 0)
''',
    "orders.py": '''"""Order handling."""

from inventory import Inventory


def place_order(inventory: Inventory, lines: dict[str, int]) -> bool:
    for sku, quantity in lines.items():
        inventory.remove(sku, quantity)
    return True
''',
    "report.py": '''"""Reporting."""

from inventory import Inventory


def stock_line(inventory: Inventory, sku: str) -> str:
    return f"{sku}: {inventory.level(sku)}"
''',
}

AGENT = [
    AgentCase(
        "pagination_bug",
        "debugging",
        {
            "pagination.py": '''def paginate(items: list, page: int, size: int) -> dict:
    """Return one page. Pages are numbered from 1. An invalid page or size raises ValueError."""
    if size < 0 or page < 0:
        raise ValueError("page and size must be positive")
    start = page * size
    pages = len(items) // size
    return {"items": items[start : start + size], "page": page, "pages": pages}
'''
        },
        "pagination.py is wrong: paginate([1,2,3,4,5], 1, 2) should return items [1, 2], page 1 and pages 3. Find and fix "
        "every defect so that the function does what its docstring says. An empty list has 0 pages.",
        """
from pagination import paginate as p
items = [1, 2, 3, 4, 5]
assert p(items, 1, 2) == {'items': [1, 2], 'page': 1, 'pages': 3}
assert p(items, 3, 2)['items'] == [5] and p(items[:4], 1, 2)['pages'] == 2 and p([], 1, 10)['pages'] == 0
for a in [(0, 2), (1, 0), (-1, 2)]:
    try: p(items, *a)
    except ValueError: pass
    else: raise AssertionError(a)
""",
        "from pagination import paginate as p\n"
        "r = p([1,2,3,4,5], 1, 2)\nassert r == {'items': [1, 2], 'page': 1, 'pages': 3}, r\nprint('ok')\n",
    ),
    AgentCase(
        "atomic_orders",
        "multi_file_edit",
        _INVENTORY,
        "Make three changes. 1) In inventory.py add an exception class InsufficientStock(Exception), raised by "
        "Inventory.remove when fewer than `quantity` items are in stock; the level then stays unchanged. 2) In orders.py "
        "make place_order all-or-nothing: if any line cannot be fulfilled, no stock changes and it returns False; "
        "otherwise it returns True. 3) In report.py make stock_line append ' (low)' when the level is below 5. Keep all "
        "existing names.",
        """
from inventory import Inventory, InsufficientStock
from orders import place_order
from report import stock_line
i = Inventory(); i.add('a', 10); i.add('b', 1)
try: i.remove('b', 2)
except InsufficientStock: pass
else: raise AssertionError('no exception')
assert i.level('b') == 1
assert place_order(i, {'a': 3, 'b': 2}) is False and i.level('a') == 10 and i.level('b') == 1
assert place_order(i, {'a': 3, 'b': 1}) is True and i.level('a') == 7 and i.level('b') == 0
assert stock_line(i, 'a') == 'a: 7' and stock_line(i, 'b') == 'b: 0 (low)'
""",
        "import inventory, orders, report\nprint('modules import without errors')\n",
    ),
    AgentCase(
        "missing_file",
        "tool_recovery",
        {
            "src_settings.py": "TIMEOUT = 30\nRETRIES = 3\n",
            "main.py": "from src_settings import TIMEOUT\n\nprint(TIMEOUT)\n",
        },
        "Read config/settings.py and change the number of retries there from 3 to 7. If that file does not exist, find "
        "where the setting really is and change it there. Do not create new files.",
        """
import pathlib, src_settings
assert src_settings.RETRIES == 7 and src_settings.TIMEOUT == 30
assert not pathlib.Path('config').exists()
""",
        "import src_settings\nprint('retries is', src_settings.RETRIES)\n",
        ["*.py", "**/*.py"],
    ),
]
