"""Simple reading of JavaScript and TypeScript source, for checks that Python code gets from its syntax tree.

It knows strings, comments and brackets, not the language. Where that is not enough it stays silent.
"""

import re

_ARGUMENTS = re.compile(r"process\.argv(?!\s*\[\s*[01]\s*\])|\bparseArgs\s*\(|from\s+[\"'](?:commander|yargs)[\"'/]")
_SERVES = re.compile(r"\.listen\s*\(|\bcreateServer\s*\(")
_REGEX_BEFORE = set("(,=:[!&|?{};\n") | {""}


def without_comments(text: str, *, strings: bool = True) -> str:
    """The same text with comments, and if wished the content of strings, replaced by spaces. Positions stay."""
    out = list(text)
    i, n, last = 0, len(text), ""

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = text[i]
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
            i = end
            continue
        if c in "\"'`" or (c == "/" and last in _REGEX_BEFORE):
            j, in_class = i + 1, False
            while j < n and (text[j] != c or in_class):
                if c != "`" and text[j] == "\n":
                    break
                if c == "/" and text[j] in "[]":
                    in_class = text[j] == "["
                j += 2 if text[j] == "\\" else 1
            if not strings or c == "/":
                blank(i + 1, j)
            i, last = j + 1, c
            continue
        if not c.isspace():
            last = c
        i += 1
    return "".join(out)




def is_program(text: str) -> bool:
    """Whether a file reads the command line and is not a server."""
    code = without_comments(text)
    return bool(_ARGUMENTS.search(code)) and not _SERVES.search(code)
