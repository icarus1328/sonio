# Unit kit

Converts a value from one unit to another on the command line:

    python -m unitkit <kind> <value> <from> <to>

`<kind>` names a converter. Each converter is a module `unitkit/<kind>.py` with one function

    convert(value: float, source: str, target: str) -> float

that raises `ValueError` for a unit it does not know. The command prints the result with four digits after the
point. For an unknown kind or unit it prints a line that starts with `error:` to stderr and ends with exit code 2.

There are no converters yet.

Tests: `python -m unittest discover tests`
