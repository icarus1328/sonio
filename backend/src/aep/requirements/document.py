"""The requirement that the generator writes.

Structure and rules follow the specification template of GitHub's Spec Kit.
Copyright GitHub, Inc., MIT licence. The originals are in shared/spec-kit.
"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

MAX_QUESTIONS = 3
MAX_LENGTH = 20_000  # what a workflow accepts
# Only the exact ones of the template: a person may want a command such as `todo [action]`.
_PLACEHOLDER = (
    r"NEEDS CLARIFICATION|\[(?:specific capability|initial state|expected outcome|boundary condition|FEATURE NAME)\b"
)


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Scenario(_Part):
    given: str = Field(min_length=2, description="Initial state, without the word Given")
    when: str = Field(min_length=2, description="Action, without the word When")
    then: str = Field(min_length=2, description="Expected outcome, concrete enough to test, without the word Then")


class Story(_Part):
    title: str = Field(min_length=3, max_length=120)
    priority: Literal["P1", "P2", "P3"] = Field(description="P1 is the most important")
    journey: str = Field(min_length=10, description="This user journey in plain language")
    scenarios: list[Scenario] = Field(min_length=1, max_length=6)


class Entity(_Part):
    name: str
    description: str = Field(description="What it represents and its key attributes")


class Question(_Part):
    question: str = Field(min_length=5)
    options: list[str] = Field(min_length=2, max_length=4, description="Suggested answers")
    assumed: str = Field(min_length=2, description="What is assumed until it is answered, as a full sentence")


_MAX_GOALS = 8


class Goals(_Part):
    goals: list[str] = Field(
        min_length=1,
        max_length=_MAX_GOALS,
        description="Everything the person wants to do with the software or get from it, one item each, as short as "
        "'sign in a visitor' or 'see the list of today'. No rules, limits or technical matters",
    )


class RequirementDocument(_Part):
    reply: str = Field(
        min_length=5,
        description="A chat message above the requirement, for somebody without technical knowledge: one or two "
        "sentences on what it covers, or on what their last message changed. No word about formats or drafts",
    )
    title: str = Field(min_length=3, max_length=80, description="Short name of the product or feature")
    overview: str = Field(min_length=20, description="What is wanted, for whom, why, and the expected end result")
    stories: list[Story] = Field(min_length=1, max_length=_MAX_GOALS)
    edge_cases: list[str] = Field(max_length=10, description="Boundary and error situations, each with what happens")
    requirements: list[str] = Field(min_length=1, max_length=20, description='Testable, each starting "System MUST"')
    entities: list[Entity] = Field(max_length=8, description="Only if data is involved")
    success: list[str] = Field(min_length=1, max_length=6, description="Measurable outcomes")
    assumptions: list[str] = Field(max_length=10)
    questions: list[Question] = Field(description=f"At most {MAX_QUESTIONS}; often empty")

    def check(self) -> None:
        self.questions = self.questions[:MAX_QUESTIONS]
        text = self.markdown()
        if found := re.search(_PLACEHOLDER, text):
            raise ValueError(f"Replace the placeholder {found[0]!r}. Put open points into questions.")
        if len(text) > MAX_LENGTH:
            raise ValueError(f"The whole text has {len(text):,} characters. Be more concise: at most {MAX_LENGTH:,}.")
        if len(set(self.requirements)) != len(self.requirements):
            raise ValueError("Some requirements are duplicates.")

    def markdown(self) -> str:
        """The text that is copied and handed to the agents."""
        lines = [f"# {self.title}", "", self.overview, "", "## User stories"]
        for number, story in enumerate(self.stories, 1):
            lines += ["", f"### {number}. {story.title} ({story.priority})", "", story.journey, ""]
            lines += [f"- Given {s.given}, when {s.when}, then {_end(s.then)}" for s in story.scenarios]
        sections = [
            ("Edge cases", self.edge_cases),
            ("Functional requirements", [f"FR-{n:03}: {r}" for n, r in enumerate(self.requirements, 1)]),
            ("Key entities", [f"{e.name}: {e.description}" for e in self.entities]),
            ("Success criteria", [f"SC-{n:03}: {c}" for n, c in enumerate(self.success, 1)]),
            ("Assumptions", [*self.assumptions, *(q.assumed for q in self.questions)]),
        ]
        for title, items in sections:
            if items:
                lines += ["", f"## {title}", "", *(f"- {_end(i)}" for i in items)]
        return "\n".join(lines) + "\n"


def document_for(goals: list[str]) -> type[RequirementDocument]:
    """The document with one story for each goal. The runtime enforces the number while the model writes.

    Models tend to stop after the first story, also when they are told that the others are missing.
    """
    stories = Field(min_length=len(goals), max_length=len(goals), description=f"In this order: {'; '.join(goals)}")
    return create_model("RequirementDocument", __base__=RequirementDocument, stories=(list[Story], stories))


def _end(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?", ":", "`")) else f"{text}."
