"""Deterministic checks for insecure Python. Small on purpose: each rule should almost never be wrong."""

import ast
import re
from dataclasses import dataclass
from pathlib import Path

_SECRET_NAME = re.compile(r"(password|passwd|secret|api_?key|token|private_?key)", re.IGNORECASE)
_KEY_MATERIAL = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{36}\b")


@dataclass(frozen=True)
class StaticFinding:
    severity: str
    category: str
    path: str
    line: int
    message: str


def scan_python(workspace: Path, files: list[str]) -> list[StaticFinding]:
    findings: list[StaticFinding] = []
    for file in files:
        path = workspace / file
        if not file.endswith(".py") or not path.is_file():
            continue
        text = path.read_text("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if _KEY_MATERIAL.search(line):
                findings.append(
                    StaticFinding("critical", "security", file, number, "A real credential is in the code.")
                )
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue  # the build check reports this
        if not file.startswith("tests/"):
            findings += [f for node in ast.walk(tree) if (f := _check(node, file))]
    return sorted(findings, key=lambda f: (f.path, f.line))


def _check(node: ast.AST, file: str) -> StaticFinding | None:
    def found(severity: str, message: str) -> StaticFinding:
        return StaticFinding(severity, "security", file, getattr(node, "lineno", 0), message)

    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if any(_SECRET_NAME.search(n) for n in names) and len(node.value.value) >= 8 and " " not in node.value.value:
            return found("medium", f"{names[0]} looks like a hardcoded credential. Read it from the environment.")
    if not isinstance(node, ast.Call):
        return None
    name = ast.unparse(node.func)
    if name in {"eval", "exec"}:
        return found("high", f"{name}() runs arbitrary code. Parse the input instead.")
    if name in {"pickle.load", "pickle.loads", "marshal.loads"}:
        return found("high", f"{name}() runs code contained in the data. Use JSON for data that others can supply.")
    if name == "os.system":
        return found("high", "os.system() passes text to a shell. Use subprocess.run with a list of arguments.")
    if name.startswith("subprocess.") and any(
        k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords
    ):
        return found("high", "shell=True allows command injection. Pass a list of arguments.")
    if name == "yaml.load" and not any(k.arg == "Loader" and "Safe" in ast.unparse(k.value) for k in node.keywords):
        return found("high", "yaml.load() can create arbitrary objects. Use yaml.safe_load().")
    if name.endswith((".execute", ".executemany", ".executescript")) and node.args:
        query = node.args[0]
        interpolated = isinstance(query, ast.JoinedStr) and any(isinstance(v, ast.FormattedValue) for v in query.values)
        if interpolated or (isinstance(query, ast.Call) and ast.unparse(query.func).endswith(".format")):
            return found("medium", "SQL is built by inserting values into text. Use query parameters.")
    return None
