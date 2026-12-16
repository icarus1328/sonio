"""The evaluation suite must itself be correct: every case is solvable, and unsolved starting points fail."""

import pytest

from aep.model_evaluation.runner import EvaluationRunner
from aep.model_evaluation.suite import AGENT, CODING

REFERENCE_CODE = {
    "merge_intervals": """
def merge_intervals(intervals):
    if any(a > b for a, b in intervals):
        raise ValueError("start after end")
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out
""",
    "parse_duration": """
import re
def parse_duration(text):
    m = re.fullmatch(r"\\s*(?:(\\d+)d)?\\s*(?:(\\d+)h)?\\s*(?:(\\d+)m)?\\s*(?:(\\d+)s)?\\s*", text, re.I)
    if not m or not any(m.groups()):
        raise ValueError(text)
    return sum(int(g or 0) * f for g, f in zip(m.groups(), (86400, 3600, 60, 1)))
""",
    "expiring_cache": """
from collections import OrderedDict
class ExpiringCache:
    def __init__(self, capacity, ttl, clock):
        self.capacity, self.ttl, self.clock, self.data = capacity, ttl, clock, OrderedDict()
    def _purge(self):
        now = self.clock()
        for k in [k for k, (_, t) in self.data.items() if now - t >= self.ttl]:
            del self.data[k]
    def put(self, key, value):
        self._purge()
        if key not in self.data and len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = (value, self.clock())
        self.data.move_to_end(key)
    def get(self, key):
        self._purge()
        if key not in self.data:
            return None
        self.data.move_to_end(key)
        return self.data[key][0]
    def __len__(self):
        self._purge()
        return len(self.data)
""",
}
REFERENCE_FILES = {
    "pagination_bug": {
        "pagination.py": """
def paginate(items, page, size):
    if size < 1 or page < 1:
        raise ValueError("page and size must be positive")
    start = (page - 1) * size
    return {"items": items[start : start + size], "page": page, "pages": -(-len(items) // size)}
"""
    },
    "atomic_orders": {
        "inventory.py": """
class InsufficientStock(Exception):
    pass
class Inventory:
    def __init__(self): self._stock = {}
    def add(self, sku, quantity): self._stock[sku] = self.level(sku) + quantity
    def remove(self, sku, quantity):
        if self.level(sku) < quantity: raise InsufficientStock(sku)
        self._stock[sku] -= quantity
    def level(self, sku): return self._stock.get(sku, 0)
""",
        "orders.py": """
def place_order(inventory, lines):
    if any(inventory.level(s) < q for s, q in lines.items()): return False
    for s, q in lines.items(): inventory.remove(s, q)
    return True
""",
        "report.py": """
def stock_line(inventory, sku):
    level = inventory.level(sku)
    return f"{sku}: {level}" + (" (low)" if level < 5 else "")
""",
    },
    "missing_file": {"src_settings.py": "TIMEOUT = 30\nRETRIES = 7\n"},
}


@pytest.fixture
def evaluator(settings, db, events, broker):
    return EvaluationRunner(settings, db, events, None, broker)  # no inference happens here


@pytest.mark.parametrize("case", CODING, ids=lambda c: c.name)
def test_coding_case_is_solvable(evaluator, case):
    solved = evaluator._workspace({"solution.py": REFERENCE_CODE[case.name]})
    assert evaluator._check(solved, case.checks, "ok") == (True, "ok")
    empty = evaluator._workspace({"solution.py": "raise SystemExit(0)\n"})
    assert evaluator._check(empty, case.checks, "ok")[0] is False


@pytest.mark.parametrize("case", AGENT, ids=lambda c: c.name)
def test_agent_case_is_solvable_and_not_already_solved(evaluator, case):
    unsolved = evaluator._workspace(case.files)
    assert evaluator._check(unsolved, case.checks, "ok")[0] is False
    solved = evaluator._workspace({**case.files, **REFERENCE_FILES[case.name]})
    assert evaluator._check(solved, case.checks, "ok") == (True, "ok")
    assert evaluator._check(solved, case.visible_checks, "ok") == (True, "ok")
