"""Engineering skills: working methods that are added to an agent's instructions for the kind of work it does.

Adapted from the Superpowers plugin 7.0.2, copyright (c) 2025 Jesse Vincent, MIT licence. The originals and the licence
are in shared/skills/superpowers. They are written for an interactive assistant with a person to talk to, so agents here
get texts that ask for what they can do: nobody answers questions while they work.

Code chooses the text from the activity. A skill never changes which tools an agent has. Whether a model gets skills at
all is a setting of that model, and it is on unless the developer turns it off.
"""

import hashlib
from dataclasses import dataclass
from enum import StrEnum


class Activity(StrEnum):
    LEAD = "lead"  # understand, plan, hand out tasks, bring the work together
    DESIGN = "design"
    IMPLEMENT = "implement"
    TEST = "test"
    DIAGNOSE = "diagnose"
    REVIEW = "review"
    VERIFY = "verify"  # the verify agent checks the finished work


# Everything after these steps builds on them, so they get the higher reasoning level of a model.
CAREFUL = frozenset({Activity.LEAD, Activity.DESIGN, Activity.DIAGNOSE, Activity.REVIEW, Activity.VERIFY})
_ENGINEERS = ("backend_engineer", "frontend_engineer", "database_engineer", "integration_engineer")


@dataclass(frozen=True)
class Guide:
    skill: str  # the names of the original skills
    roles: tuple[str, ...]
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


_OPENING = (
    "Working method. Nobody can answer questions while you work: decide, write down what you assumed, and go on.\n"
)
_EVIDENCE = """\
Evidence before claims (verification-before-completion):
- "It should work" is not a result. Before you say that something works, run it in this session and read the output.
- The last run came after your last change.
- Say what you ran and what you saw. If something does not work, say so: a report that hides it costs more later.
"""

GUIDES: dict[Activity, Guide] = {
    Activity.LEAD: Guide(
        "brainstorming, writing-plans, dispatching-parallel-agents, subagent-driven-development, executing-plans, "
        "verification-before-completion",
        ("lead",),
        """\
Understand before you build (brainstorming):
- Say to yourself what is wanted, for whom, and why. The why decides the hundred details that the request leaves open.
- Think of two or three ways to build it, with what each one costs, and choose one. Write the choice and the reason
  into the plan.
- Only what the request says is a requirement. What you filled in is an assumption, and you write it down as one.

Plan so that others can build from it (writing-plans):
- Decide which parts exist and what each one is responsible for before anything is written.
- A task is the smallest piece that can be tested on its own. Vague words such as "handle errors properly" are defects
  of a plan: name the error and the behaviour.
- Go through the request once more: every part of it is in a task.

Hand out work (dispatching-parallel-agents, subagent-driven-development):
- Hand out at the same time only tasks that do not touch the same files and do not need each other's result.
- An agent starts with nothing but the project and your instructions. Give it the goal, the files, the interfaces it
  has to keep to, what it must not touch, and what you want back.
- Read what comes back as a claim, not as a fact. Look at the code and run it before you build on it.
- If an agent could not do its task, find out why before you hand it out again: with the same instructions it fails again.

Follow your plan (executing-plans): do the tasks in their order, and when the plan turns out wrong, change the plan
and say so in tasks.md, instead of quietly doing something else.

"""
        + _EVIDENCE,
    ),
    Activity.DESIGN: Guide(
        "brainstorming, writing-plans",
        ("software_architect",),
        """\
- Compare two or three real alternatives before you decide, and say what each one costs.
- Decide which parts exist and what each one is responsible for. Each part has one clear responsibility and an
  interface that others can rely on before the code exists.
- In an existing project, follow its patterns and structure.
- Before you finish, check that the names fit together: what one part uses from another is exactly what that part offers.
""",
    ),
    Activity.IMPLEMENT: Guide(
        "test-driven-development, executing-plans, verification-before-completion",
        _ENGINEERS,
        """\
Test first (test-driven-development):
- Write a test for a behaviour before the code, run it, and see it fail for the right reason: because the behaviour is
  missing. A test that passes at once checks nothing, or the behaviour was there already: find out which.
- Then write the code that makes it pass, and run the tests again. Fix the code, not the test, unless the test
  contradicts what was asked.
- For each test, know which mistake in the code would make it fail.

Follow your task (executing-plans): build what it says, with its names and files. If it cannot work as written, do not
guess around it: build what is possible and report exactly what is wrong with it.

"""
        + _EVIDENCE,
    ),
    Activity.TEST: Guide(
        "test-driven-development, verification-before-completion",
        ("qa_engineer",),
        """\
Tests that prove something (test-driven-development):
- For each test, name the mistake in the code that would make it fail. If you cannot name one, the test checks nothing.
- Expected values follow from what the software is meant to do. A value that its own code calculated proves nothing.
- Check what a user of the software would see, not how it works inside.
- Test the boundary and the failure case, not only the usual one.
- Never weaken, skip or delete a correct test to make it pass.

"""
        + _EVIDENCE,
    ),
    Activity.DIAGNOSE: Guide(
        "systematic-debugging, verification-before-completion",
        ("debugging_engineer",),
        """\
Find the cause before you think about a fix (systematic-debugging):
1. Read the complete error, with its file names and line numbers. It often names the cause.
2. Reproduce the failure, so that you can see when it is gone.
3. State one hypothesis in the form "X is the cause because Y", and test it with one small experiment.
4. If a value is wrong, trace it back to the place where it is wrong for the first time. That place is the cause.
5. If the facts contradict the hypothesis, form a new one. Do not pile fixes on top of each other.
6. Make one change that removes the cause, and run it again. If three fixes did not help, the design is in question:
   say so in your report.

"""
        + _EVIDENCE,
    ),
    Activity.REVIEW: Guide(
        "requesting-code-review, receiving-code-review",
        ("code_reviewer",),
        """\
- Go through what was asked, part by part, and find the code that does it. Look for parts that are missing, only half
  done, or misunderstood.
- Then look at error handling, edge cases, data that can be lost, security, and whether the code fits what surrounds it.
- Read the code before you report it, and try the case that you think fails. For every finding, name the file, the
  input and the wrong result.
- Judge severity by the real effect. Say what is serious and what is small.
""",
    ),
    Activity.VERIFY: Guide(
        "verification-before-completion",
        ("verifier",),
        """\
Evidence before claims:
- A claim that something works needs a command that you ran in this session and output that you read.
- "The tests pass" is a claim about the tests. Look at what the software itself does, also with wrong and empty input.
- Do not accept what others wrote in their reports. Check it.
- Say exactly what you ran and what you saw, for every criterion.
""",
    ),
}
_BY_ROLE = {role: activity for activity, guide in GUIDES.items() for role in guide.roles}


def activity_of(role: str) -> Activity:
    """What kind of work an agent with this role does."""
    return _BY_ROLE.get(role, Activity.IMPLEMENT)


def guide_for(activity: Activity) -> Guide | None:
    return GUIDES.get(activity)


def instructions_with(instructions: str, guide: Guide | None) -> str:
    """The role comes first. Both stay in view for the whole run, because instructions are never shortened."""
    return f"{instructions.rstrip()}\n\n{_OPENING}{guide.text}" if guide else instructions
