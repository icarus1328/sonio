"""Parsing of JUnit XML reports. A report is untrusted input: project code ran in the process that wrote it."""

import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass(frozen=True)
class TestCase:
    __test__ = False
    name: str  # for example "tests/acceptance/test_api.py::test_ac_1_creates"
    outcome: str  # passed | failed | error | skipped
    duration_s: float
    message: str | None

    @property
    def function(self) -> str:
        return self.name.rsplit("::", 1)[-1].split("[", 1)[0]


def parse_junit(raw: bytes | None) -> list[TestCase] | None:
    """Returns None when there is no usable report, which must never be read as "no failures"."""
    if raw is None or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return None
    try:
        root = ET.fromstring(raw)  # noqa: S314 - entity declarations are rejected above
    except ET.ParseError:
        return None
    cases = []
    for case in root.iter("testcase"):
        outcome, message = "passed", None
        for tag, value in (("skipped", "skipped"), ("failure", "failed"), ("error", "error")):
            node = case.find(tag)
            if node is not None:
                outcome = value
                message = f"{node.get('message') or ''}\n{node.text or ''}".strip()[:4000]
        file = case.get("classname", "").replace(".", "/")
        name = f"{file}.py::{case.get('name', '')}" if file else case.get("name", "")
        cases.append(TestCase(name, outcome, float(case.get("time") or 0), message))
    return cases
