"""Building an application in stages: one for each user story of a requirement, each on top of the one before.

This is the tasks and implement step of GitHub's Spec Kit: the first story also lays the foundation, and every story is
a piece of work of its own that is designed, built, tested and merged before the next one starts. So the size of an
application is not bound by what fits into one design. The scenarios of a story are its acceptance criteria, word for
word: nobody summarises them again.
"""

import re
from dataclasses import dataclass, field

_STORY = re.compile(r"^### (?:\d+\.\s*)?(.+?)\s*(?:\((P\d)\))?\s*$")
_SECTION = re.compile(r"^## (.+?)\s*$")


@dataclass
class StagePlan:
    title: str
    description: str
    criteria: list[str]  # the scenarios, as the developer agreed to them
    notes: list[str] = field(default_factory=list)  # requirements that go with it and have no test of their own
    priority: str = "P1"

    def request(self, number: int, total: int, product: str) -> str:
        """What the agents of this stage are asked for."""
        lines = [f'Stage {number} of {total} of "{product}": {self.title}', "", self.description, ""]
        lines += [f"- {c}" for c in self.criteria]
        if number == 1:
            lines += ["", "This is the first stage. It also sets up the application that the later stages add to."]
        else:
            lines += ["", "The earlier stages are built. Add this one to them, and keep what they do working."]
        if self.notes:
            lines += ["", "Check that the application does each of these, and build what is missing:"]
            lines += [f"- {n}" for n in self.notes]
        return "\n".join(lines)


def title_of(document: str) -> str:
    first = next((line for line in document.splitlines() if line.startswith("# ")), "")
    return first[2:].strip() or "the application"


def split_into_stages(document: str) -> list[StagePlan]:
    """The stages of a requirement that has several user stories, the most important first. Otherwise nothing."""
    sections: dict[str, list[str]] = {}
    current = ""
    for line in document.splitlines():
        if found := _SECTION.match(line):
            current = found[1].lower()
            sections[current] = []
        elif current:
            sections[current].append(line)
    stories: list[StagePlan] = []
    for line in sections.get("user stories", []):
        if found := _STORY.match(line):
            stories.append(StagePlan(found[1].strip(), "", [], priority=found[2] or "P1"))
        elif stories and line.strip().startswith("- "):
            stories[-1].criteria.append(line.strip()[2:].strip())
        elif stories and line.strip():
            stories[-1].description = f"{stories[-1].description} {line.strip()}".strip()
    stories = [s for s in stories if s.criteria]
    if len(stories) < 2:
        return []
    stories.sort(key=lambda s: s.priority)  # stable: stories of the same priority keep their order
    for story in stories:
        story.description = story.description or story.title

    def items(name: str) -> list[str]:
        return [x.strip()[2:].strip() for x in sections.get(name, []) if x.strip().startswith("- ")]

    edges, rules = items("edge cases"), items("functional requirements")
    if edges:  # they and the numbered requirements concern all stories, so they come when all are there
        text = "Boundary and error situations of the whole application. Each one behaves as described."
        stories.append(StagePlan("Edge cases and requirements", text, edges, rules, "P9"))
    return stories
