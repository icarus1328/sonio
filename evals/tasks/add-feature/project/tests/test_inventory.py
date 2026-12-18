import tempfile
import unittest
from pathlib import Path

from inventory.cli import main
from inventory.report import as_lines
from inventory.store import Store


class InventoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.file = str(Path(tempfile.mkdtemp()) / "stock.json")

    def test_adding_twice_adds_up(self) -> None:
        store = Store(self.file)
        store.add("nails", 5)
        self.assertEqual(store.add("nails", 2), 7)

    def test_lines_are_sorted(self) -> None:
        self.assertEqual(as_lines({"b": 1, "a": 2}), ["a: 2", "b: 1"])

    def test_the_command_line_adds(self) -> None:
        self.assertEqual(main(["--file", self.file, "add", "nails", "3"]), 0)
        self.assertEqual(Store(self.file).items(), {"nails": 3})


if __name__ == "__main__":
    unittest.main()
