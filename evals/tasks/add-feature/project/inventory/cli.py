"""Command line of the inventory: `python -m inventory.cli --file stock.json add NAME AMOUNT` and `list`."""

import argparse
import sys

from inventory.report import as_lines
from inventory.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    parser.add_argument("--file", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("name")
    add.add_argument("amount", type=int)
    commands.add_parser("list")
    args = parser.parse_args(argv)
    store = Store(args.file)
    if args.command == "add":
        try:
            print(f"{args.name}: {store.add(args.name, args.amount)}")
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
    else:
        print("\n".join(as_lines(store.items())) or "(empty)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
