"""Engineering skills: short working methods that are added to an agent's instructions for one kind of activity.

Adapted from the Superpowers plugin 7.0.2, copyright (c) 2025 Jesse Vincent, MIT licence. The originals, the licence and
the reasons for leaving skills out are in shared/skills/superpowers. They are written for an interactive assistant with a
shell, Git and a person to talk to, so agents here get shortened texts that only ask for what their tools can do.

Code chooses the text from the activity. The model cannot request, add or change skills, and a skill never changes which
tools an agent has or what it may write. Whether a model gets skills at all is a setting of that model.
"""

import hashlib
from dataclasses import dataclass
from enum import StrEnum


class Activity(StrEnum):
    ANALYSE = "analyse"
    DESIGN = "design"
    PLAN = "plan"
    IMPLEMENT = "implement"
    SETUP = "setup"  # tools, packages and commands
    BUILD = "build"  # everything at once, by the main engineer
    ACCEPTANCE = "acceptance"
    DIAGNOSE = "diagnose"
    REPAIR = "repair"
    REVIEW = "review"
    ADDRESS_REVIEW = "address_review"
    FOLLOW_UP = "follow_up"
    TRIAL = "trial"


# Everything after these steps builds on them, so they get the higher reasoning level of a model. Writing code and tests
# does not: it takes many calls, and running the result shows mistakes anyway.
CAREFUL = frozenset(Activity) - {Activity.SETUP, Activity.IMPLEMENT, Activity.BUILD, Activity.ACCEPTANCE}


@dataclass(frozen=True)
class Guide:
    skill: str  # the name of the original skill
    roles: tuple[str, ...]
    text: str
    uses_tools: bool = True  # False for roles that only return structured output

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


_OPENING = (
    "Working method for this activity. Your rules above, the task and its file permissions come first. "
    "Nobody can answer questions: decide from the specification and continue.\n"
)
_ENGINEERS = ("backend_engineer", "database_engineer", "integration_engineer")

# ANALYSE, TRIAL, REPAIR and FOLLOW_UP have no guide. The first two have no fitting skill. For REPAIR the diagnosis is the method.
# FOLLOW_UP must judge only the listed problems.
GUIDES: dict[Activity, Guide] = {
    Activity.DESIGN: Guide(
        "writing-plans",
        ("software_architect",),
        """\
- Decide which files exist and what each one is responsible for before anything else. Each file has one clear
  responsibility and a well-defined interface. Few cohesive files are better than many small ones.
- Files that change together belong together. Split by responsibility, not by technical layer.
- In an existing project, follow its established patterns and structure.
- Before you answer, check that names fit together: every name, parameter and return type that one module uses from
  another is exactly the one in that module's public interface.
""",
        uses_tools=False,
    ),
    Activity.PLAN: Guide(
        "writing-plans",
        ("project_manager",),
        """\
- A task is the smallest unit that can be tested on its own. Split only where one part could be right while its
  neighbour is wrong.
- The engineer sees the specification, the architecture and your description. Use the description for the decisions they
  cannot make alone: exact values, limits, behaviour in the failure cases, and what must stay unchanged.
- Vague words such as "handle errors appropriately" are defects of a plan. Name the error and the behaviour.
- Before you answer, go through the specification: every requirement must be covered by the description of a task.
""",
        uses_tools=False,
    ),
    Activity.IMPLEMENT: Guide(
        "test-driven-development",
        _ENGINEERS,
        """\
Write the tests first, in one batch:
1. Write all unit tests for your task, about three to eight, in your unit test file. Each test checks one behaviour that
   the specification asks for, with a literal expected result. For each test, know which mistake in the code would make
   it fail. A test that no mistake can break is worthless.
2. Call run_tests once and look at why the tests fail. They must fail because the behaviour is missing. For a new module,
   an import error for exactly that module is the correct failure. If a new test passes already, the behaviour exists or
   the test checks nothing: find out which.
3. Write the complete code: everything the specification asks of your task, not only what your tests cover, and nothing
   that it does not ask for.
4. Call run_tests. If a test fails, fix the code. Change a test only if it contradicts the specification.
5. Before you finish, compare your code with the task description once more: is every requirement and failure case there?
Work in this one round, not in one round for each behaviour, because your steps are limited.
Existing code stays. Keep every function and class that your task does not ask you to take out.
""",
    ),
    Activity.BUILD: Guide(
        "verification-before-completion",
        ("main_engineer",),
        """\
Evidence before claims:
- "It should work" is not a result. Before you say that something works, run it in this session and read the output.
- Work in small rounds: write a part, run it, look at it. Find mistakes while there is little that can cause them.
- When something fails, read the whole message first. Say what you think the cause is, and check that with one small
  script before you change anything. If two changes did not help, your idea of the cause is wrong: look again.
- For each test, know which mistake in the code would make it fail. A test that no mistake can break is worthless.
- Before you finish: the last test run came after your last change, it passed, and you have seen the program do what the
  request asks for, also with wrong input.
""",
    ),
    Activity.ACCEPTANCE: Guide(
        "test-driven-development",
        ("qa_engineer",),
        """\
Rules for tests that prove something:
- For each test, name to yourself the mistake in the code that would make it fail. If you cannot name one, the test checks
  nothing.
- Expected values are literals that follow from the criterion. A value that the project's own code calculated proves
  nothing.
- Check the result that a user of the code would see, not how the code works inside.
- Test the boundary and the failure case that the criterion names. After an expected error, also check that nothing
  changed, if the criterion says so.
- Test a message, limit or name that the criterion states exactly as it is stated.
- The code already exists, so a test that passes at once is normal. Never change a correct test to make it pass or fail.
""",
    ),
    Activity.DIAGNOSE: Guide(
        "systematic-debugging",
        ("debugging_engineer",),
        """\
Find the cause before you think about a fix:
1. Read the complete error, with its file names and line numbers. It often names the cause.
2. State one hypothesis in the form "X is the cause because Y".
3. Test it with one script in run_script that calls the project's code with the failing input and prints the values at each
   step. Look for a fact that would disprove the hypothesis.
4. If a value is wrong, trace it back to the place where it is wrong for the first time. That place is the cause. The
   line that fails is often only where it shows.
5. If similar code in the project works, compare the two and consider every difference.
6. If the facts contradict the hypothesis, form a new one. Do not collect several possible causes.
Always check as well whether the expected value in the test is right: calculate it from the specification.
If the same failure remains after an earlier repair, its explanation was wrong or incomplete: look for another cause.
Try out changed copies of a function inside your script. Scripts cannot change project files.
You have about 10 steps. Call finish by step 8 with the cause, the file and function, and the values you observed.
If you are not certain, give the most probable cause and say which fact is missing.
""",
    ),
    Activity.REVIEW: Guide(
        "requesting-code-review",
        ("code_reviewer",),
        """\
- Go through the specification requirement by requirement and find the code that fulfils it. Look for requirements that
  are missing, only partly done, or misunderstood.
- Then look at error handling, edge cases, data that can be lost, security, and whether the code fits what surrounds it.
- Read the code before you report it. For every finding, name the function, the input and the wrong result.
- Judge severity by the real effect. Where the specification says nothing, medium is the highest fitting
  severity, unless the code is exploitable or loses data.
- You do not see the tests. Report nothing about tests or about files that are not shown.
""",
        uses_tools=False,
    ),
    Activity.ADDRESS_REVIEW: Guide(
        "receiving-code-review",
        ("backend_engineer", "main_engineer"),
        """\
The reviewer can be wrong. Check each finding before you change anything:
1. Read the code that the finding names, and reproduce the claimed problem with run_script.
2. If it is real, make the smallest change that fixes it. Deal with findings one at a time, the most serious first.
3. If you cannot reproduce it, or the specification contradicts it, leave that code as it is.
4. Keep every public function and its signature. Search for callers before you change behaviour.
5. Run the tests after your changes.
In your finish summary, write one line for each finding number: fixed, or not a real problem and the evidence for that.
""",
    ),
}


def guide_for(activity: Activity) -> Guide | None:
    return GUIDES.get(activity)


def instructions_with(instructions: str, guide: Guide | None) -> str:
    """The role comes first. Both stay in view for the whole run, because instructions are never shortened."""
    return f"{instructions.rstrip()}\n\n{_OPENING}{guide.text}" if guide else instructions
