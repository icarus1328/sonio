"""The command line of the kit. A converter is found by its name: unitkit/<kind>.py."""

import importlib
import sys


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: python -m unitkit <kind> <value> <from> <to>", file=sys.stderr)
        return 2
    kind, value, source, target = argv
    try:
        converter = importlib.import_module(f"unitkit.{kind}")
    except ModuleNotFoundError:
        print(f"error: unknown kind {kind}", file=sys.stderr)
        return 2
    try:
        result = converter.convert(float(value), source, target)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{result:.4f}")
    return 0
