"""Structured proposals that models produce. Code validates them before anything is stored."""

import re

from pydantic import BaseModel, ConfigDict, Field


class _Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PartCoverage(_Proposal):
    part: int = Field(description="Number of the part of the request")
    testable: bool = Field(
        description="True if using the program can show it. False only for things like the programming language"
    )
    criteria: list[int] = Field(description="Numbers of the criteria that test this part; often empty")
    missing: list[str] = Field(description="Every demand in this part that none of them tests, each as a full sentence")


class RequestCoverage(_Proposal):
    """Shows which parts of a request a specification leaves out. Models tend to stop early without noticing."""

    parts: list[PartCoverage] = Field(min_length=1)

    def check(self, request: list[str], criteria: int) -> None:
        answered = {p.part for p in self.parts}
        if left := [n for n in range(1, len(request) + 1) if n not in answered]:
            raise ValueError(f"These parts of the request are not in your answer: {', '.join(map(str, left))}")
        self.parts = [p for p in self.parts if 1 <= p.part <= len(request)]
        for part in self.parts:
            part.criteria = [n for n in part.criteria if 1 <= n <= criteria]

    def gaps(self, request: list[str]) -> list[str]:
        found: list[str] = []
        for part in sorted(self.parts, key=lambda p: p.part):
            named = [m.strip() for m in part.missing if m.strip()]
            # A part that nothing tests is a gap as a whole, also if the model names none.
            found += named or ([request[part.part - 1]] if part.testable and not part.criteria else [])
        return list(dict.fromkeys(found))


def split_request(text: str) -> list[str]:
    """The sentences and clauses of a request. Very short pieces stay with the one before."""
    # Sections of a generated requirement that explain instead of demanding something. Agents still see them.
    text = re.sub(r"(?ms)^## (?:Key entities|Success criteria|Assumptions)\n.*?(?=^## |\Z)", "", text)
    parts: list[str] = []
    for piece in re.split(r"(?<=[.;!?])\s+|\n+", text):
        piece = piece.strip()
        if piece and not re.match(r"#+ ", piece):  # a Markdown heading demands nothing
            if parts and len(piece.split()) < 3:
                parts[-1] += f" {piece}"
            else:
                parts.append(piece)
    return parts
