"""Parsing of JUnit XML reports. A report is untrusted input: project code ran in the process that wrote it."""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

_CRITERION = re.compile(r"test_ac_(\d+)(?:_|$)|AC[ _-]?(\d+)\b", re.IGNORECASE)
_SOURCE = re.compile(r"\.[cm]?[jt]sx?$")


@dataclass(frozen=True)
class TestCase:
    __test__ = False
    name: str  # for example "tests/acceptance/test_api.py::test_ac_1_creates"
    outcome: str  # passed | failed | error | skipped
    duration_s: float
    message: str | None

    @property
    def function(self) -> str:
        name = self.name.rsplit("::", 1)[-1]
        return name.split("[", 1)[0] if ".py::" in self.name else name

    def criterion(self) -> int | None:
        """The acceptance criterion that a test is named after: test_ac_3_total, or "AC 3: total" in other languages."""
        for part in self.function.split(" > "):
            if match := _CRITERION.match(part):
                return int(match[1] or match[2])
        return None


def _root(raw: bytes | None) -> ET.Element | None:
    if raw is None or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return None
    try:
        root = ET.fromstring(raw)  # noqa: S314 - entity declarations are rejected above
    except ET.ParseError:
        return None
    return root if root.tag in ("testsuites", "testsuite") else None


def _case(name: str, case: ET.Element) -> TestCase:
    outcome, message = "passed", None
    for tag, value in (("skipped", "skipped"), ("failure", "failed"), ("error", "error")):
        node = case.find(tag)
        if node is not None:
            outcome = value
            message = f"{node.get('message') or ''}\n{node.text or ''}".strip()[:4000]
    return TestCase(name, outcome, float(case.get("time") or 0), message)


def parse_junit(raw: bytes | None) -> list[TestCase] | None:
    """Returns None when there is no usable report, which must never be read as "no failures"."""
    root = _root(raw)
    if root is None:
        return None
    cases = []
    for case in root.iter("testcase"):
        file = case.get("classname", "").replace(".", "/")
        cases.append(_case(f"{file}.py::{case.get('name', '')}" if file else case.get("name", ""), case))
    return cases


def _in_project(file: str, root: Path) -> str:
    """The path of a test file in the project. Reports contain the place of the copy, with either kind of slash."""
    path, base = file.replace("\\", "/").removeprefix("file:///"), root.as_posix().rstrip("/") + "/"
    return path[len(base) :] if path.lower().startswith(base.lower()) else path


def parse_node_junit(raw: bytes | None, root: Path, prefix: str) -> list[TestCase] | None:
    """Reports of Node's test runner and of Vitest. `prefix` is the folder that Vitest's paths start from."""
    tree = _root(raw)
    if tree is None:
        return None
    cases = []

    def visit(node: ET.Element, groups: list[str]) -> None:
        for child in node:
            name = child.get("name", "")
            if child.tag == "testsuite":
                # Vitest names a suite after the file, which every test in it repeats.
                visit(child, groups if _SOURCE.search(name) else [*groups, name])
            elif child.tag == "testcase":
                file = child.get("file")
                path = _in_project(file, root) if file else prefix + child.get("classname", "")
                if path in (_in_project(name, root), prefix + name):
                    name = "the file itself"
                cases.append(_case(f"{path}::{' > '.join([*groups, name])}", child))

    visit(tree, [])
    return cases


def parse_jest(raw: bytes | None, root: Path) -> list[TestCase] | None:
    try:
        cases = []
        for file in json.loads(raw or b"null")["testResults"]:
            path = _in_project(file["name"], root)
            if not file["assertionResults"] and file["status"] == "failed":
                cases.append(TestCase(f"{path}::the file itself", "failed", 0, str(file["message"])[:4000]))
            for test in file["assertionResults"]:
                outcome = {"passed": "passed", "failed": "failed"}.get(test["status"], "skipped")
                name = " > ".join([*test["ancestorTitles"], test["title"]])
                message = "\n".join(test.get("failureMessages") or [])[:4000] or None
                cases.append(TestCase(f"{path}::{name}", outcome, (test.get("duration") or 0) / 1000, message))
        return cases
    except (ValueError, KeyError, TypeError):
        return None
