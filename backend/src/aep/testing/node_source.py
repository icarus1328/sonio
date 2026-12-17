"""Simple reading of JavaScript and TypeScript source, for checks that Python code gets from its syntax tree.

It knows strings, comments and brackets, not the language. Where that is not enough it stays silent.
"""

import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from aep.security.static_scan import KEY_MATERIAL, SECRET_NAME, StaticFinding
from aep.testing.acceptance import AcceptanceReport

_CRITERION = re.compile(r"^AC[ _-]?(\d+)\b", re.IGNORECASE)
_TEST_CALL = re.compile(r"(?<![\w.$])(?:test|it)((?:\.\w+)*)\s*\(")
_ASSERTION = re.compile(r"\b(?:assert|expect)\b|\.(?:assert|plan)\b")
_ARGUMENTS = re.compile(r"process\.argv(?!\s*\[\s*[01]\s*\])|\bparseArgs\s*\(|from\s+[\"'](?:commander|yargs)[\"'/]")
_SERVES = re.compile(r"\.listen\s*\(|\bcreateServer\s*\(")
_STARTS = re.compile(r"\b(?:spawn|spawnSync|exec|execSync|execFile|execFileSync|fork)\b")
_IMPORTS_PROJECT = re.compile(r"(?:from|import|require\()\s*\(?\s*[\"']\.\.?/")
# A path from the test file, which a started process would look up from the folder that the tests run in.
_PATH_FROM_TEST = re.compile(r"^(?!.*\b(?:from|import|require)\b).*[\"'`](\.\./[^\"'`\n]+\.[cm]?[jt]sx?)[\"'`]", re.M)
_OWN_FOLDER = re.compile(r"\bimport\.meta\b|\b__dirname\b|\b__filename\b")
_EXPORT = re.compile(
    r"^export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var)\s+([A-Za-z_$][\w$]*)", re.M
)
_EXPORT_LIST = re.compile(r"^export\s*\{([^}]*)\}", re.M)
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


def _closing(plain: str, start: int) -> int:
    """Position after the bracket that closes the one at `start`. `plain` has no strings or comments."""
    depth = 0
    for k in range(start, len(plain)):
        depth += (plain[k] in "([{") - (plain[k] in ")]}")
        if not depth:
            return k + 1
    return len(plain)


def read_tests(text: str) -> list[tuple[str, str, str]]:
    """Title, modifiers such as ".skip", and body of every test in a file."""
    plain, code = without_comments(text, strings=False), without_comments(text)
    found = []
    for match in _TEST_CALL.finditer(plain):
        start = match.end() - 1
        call = code[start : _closing(plain, start)]
        title = re.match(r"\(\s*(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'|`([^`]*)`)", call)
        if title:
            found.append((next(g for g in title.groups() if g is not None), match[1], call[title.end() :]))
    return found


def is_program(text: str) -> bool:
    """Whether a file reads the command line and is not a server."""
    code = without_comments(text)
    return bool(_ARGUMENTS.search(code)) and not _SERVES.search(code)


def inspect_tests(
    workspace: Path,
    directory: str,
    criteria: set[int],
    programs: Sequence[str],
    pattern: re.Pattern[str],
    file: str | None,
) -> AcceptanceReport:
    """The rules of inspect_acceptance_tests, for JavaScript."""
    report = AcceptanceReport()
    if file:
        files = [workspace / file]
    else:
        files = sorted(f for f in (workspace / directory).rglob("*.*") if pattern.search(f.name))
    for path in files:
        relative = path.relative_to(workspace).as_posix()
        text = path.read_text("utf-8", errors="replace")
        code = without_comments(text)
        starts = bool(_STARTS.search(code))
        if not starts and not _IMPORTS_PROJECT.search(code):
            report.problems.append(f"{relative} neither imports a project file nor starts one, so it cannot test it.")
            continue
        if starts and not _OWN_FOLDER.search(code) and (wrong := _PATH_FROM_TEST.search(code)):
            right = f" Write {programs[0].split()[-1]} instead." if programs else ""
            report.problems.append(
                f"{relative} starts {wrong[1]}, but tests run in the project root, where it does not exist.{right}"
            )
        helpers = set(re.findall(r"(?:function\s+|(?:const|let)\s+)([A-Za-z_$][\w$]*)", code))
        for title, modifiers, body in read_tests(text):
            match = _CRITERION.match(title)
            label = f'{relative}: the test "{title[:80]}"'
            if not match or int(match[1]) not in criteria:
                report.problems.append(f"{label} is not named after an existing criterion, such as AC {min(criteria)}.")
            elif re.search(r"skip|todo|fails|failing", modifiers) or re.search(r"\b(?:skip|todo)\s*(?::|\()", body):
                report.problems.append(f"{label} is skipped.")
            elif programs and not starts:
                report.problems.append(
                    f"{label} does not start the program. Run it as a user does: "
                    f"spawnSync(process.execPath, {list(programs[0].split()[1:])}, ...), without calling its functions."
                )
            elif not _ASSERTION.search(body) and not any(re.search(rf"\b{re.escape(h)}\s*\(", body) for h in helpers):
                report.problems.append(f"{label} asserts nothing.")
            else:
                report.covered.add(int(match[1]))
    if missing := sorted(criteria - report.covered):
        names = ", ".join(f"AC {n}" for n in missing)
        report.problems.append(
            f'No usable test exists for these criteria: {names}. Name tests test("AC <number>: ...").'
        )
    return report


def exported(text: str) -> set[str]:
    code = without_comments(text)
    names = set(_EXPORT.findall(code))
    for group in _EXPORT_LIST.findall(code):
        names |= {part.split(" as ")[-1].strip() for part in group.split(",") if part.strip()}
    return names


def careless_edits(before: str | None, after: str) -> list[str]:
    if before is None or re.search(r"^export\s*\*", after, re.M):
        return []
    gone = sorted(exported(before) - exported(after))
    return (
        [f"the export {', '.join(gone)} was removed; restore it unless your task asks for its removal"] if gone else []
    )


def unused_offers(sources: dict[str, str], programs: set[str]) -> list[str]:
    """Exports of one file that no other code of a program mentions. Files that are started themselves are left out."""
    words = {path: Counter(re.findall(r"[A-Za-z_$][\w$]*", without_comments(text))) for path, text in sources.items()}
    return [
        f"{path} offers {name}"
        for path, text in sources.items()
        if path not in programs
        for name in sorted(exported(text))
        if words[path][name] < 2 and not any(name in w for p, w in words.items() if p != path)
    ]


_RULES = [
    (r"(?<![\w.$])eval\s*\(", "high", "eval() runs arbitrary code. Parse the input instead."),
    (r"\bnew\s+Function\s*\(", "high", "new Function() runs arbitrary code. Parse the input instead."),
    (
        r"(?<![\w.$])(?:exec|execSync)\s*\(\s*(?:`[^`]*\$\{|[^\"'`)]*\+)",
        "high",
        "exec() passes text to a shell. Use execFile or spawn with a list of arguments.",
    ),
    (r"\bshell\s*:\s*true\b", "high", "shell: true allows command injection. Pass a list of arguments."),
    (
        r"\.(?:innerHTML|outerHTML)\s*\+?=(?!=)\s*(?![\"'][^\"']*[\"']\s*;|``)[^;\n]*(?:\$\{|\+|\w)",
        "medium",
        "Setting innerHTML from data can run scripts contained in it. Use textContent, or escape the data.",
    ),
    (
        r"\.(?:prepare|exec|query|run)\s*\(\s*`[^`]*\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^`]*\$\{",
        "medium",
        "SQL is built by inserting values into text. Use query parameters.",
    ),
]
_ASSIGNED_SECRET = re.compile(r"(?:const|let|var)\s+(\w+)\s*(?::\s*string\s*)?=\s*[\"']([^\"'\s]{8,})[\"']")


def scan(file: str, text: str) -> list[StaticFinding]:
    found = []
    code, bare = without_comments(text), without_comments(text, strings=False)

    def add(severity: str, position: int, message: str) -> None:
        found.append(StaticFinding(severity, "security", file, code.count("\n", 0, position) + 1, message))

    for match in KEY_MATERIAL.finditer(text):
        add("critical", match.start(), "A real credential is in the code.")
    for pattern, severity, message in _RULES:
        for match in re.finditer(pattern, code):
            if bare[match.start()] == code[match.start()]:  # otherwise it is only text
                add(severity, match.start(), message)
    for match in _ASSIGNED_SECRET.finditer(code):
        if SECRET_NAME.search(match[1]):
            add("medium", match.start(), f"{match[1]} looks like a hardcoded credential. Read it from the environment.")
    return sorted(found, key=lambda f: f.line)
