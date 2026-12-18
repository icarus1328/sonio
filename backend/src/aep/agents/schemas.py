"""Structured proposals that models produce. Code validates them before anything is stored."""

import re
from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from aep.domain.errors import PolicyViolationError
from aep.execution.paths import resolve_in_workspace


class _Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")


_TEST_FILE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
_GROUP = 8  # tasks that a plan made without a model shows together. No list that a model writes has a limit.


class FunctionalRequirement(_Proposal):
    title: str = Field(min_length=3)
    description: str = Field(min_length=3)
    acceptance_criteria: list[str] = Field(min_length=1)


class RequirementsSpec(_Proposal):
    title: str = Field(min_length=3)
    functional: list[FunctionalRequirement] = Field(min_length=1)
    non_functional: list[str]
    assumptions: list[str]
    open_questions: list[str]

    def check(self) -> None:
        seen: set[str] = set()
        for part in self.functional:  # asking again for this would cost minutes
            found: dict[str, str] = {}
            for criterion in part.acceptance_criteria:
                found.setdefault(criterion.strip().lower(), criterion)
            part.acceptance_criteria = [c for k, c in found.items() if k not in seen]
            seen |= set(found)
        self.functional = [f for f in self.functional if f.acceptance_criteria]
        criteria = [c.strip().lower() for f in self.functional for c in f.acceptance_criteria]
        if any(len(c) < 15 for c in criteria):
            raise ValueError("Every acceptance criterion must be a full sentence with a concrete expected result.")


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


class LanguageChoice(_Proposal):
    language: str = Field(
        min_length=1,
        description="The programming languages to write this in, joined by +, for example python or go or "
        "python+javascript. Without HTML, CSS, SQL and data formats",
    )


class ModuleDesign(_Proposal):
    path: str = Field(description="File path from the project root, for example app/store.py")
    purpose: str
    public_interface: list[str] = Field(description="Exact signatures with types, exceptions and behaviour")
    uses: list[str] = Field(description="Paths of the modules in this list that this module imports; often empty")


class DecisionProposal(_Proposal):
    title: str
    context: str
    decision: str
    alternatives: list[str]
    consequences: str


class ArchitecturePlan(_Proposal):
    overview: str
    modules: list[ModuleDesign] = Field(min_length=1)
    packages: list[str] = Field(description="Packages needed beyond the standard library")
    decisions: list[DecisionProposal]
    # The other documents of the plan step of Spec Kit. Empty where a project has nothing to say there.
    research: str = Field("", description="What you compared before choosing the technologies, and why these won")
    data_model: str = Field(
        "", description="Every entity with its fields, types, rules and relations. Empty if no data is stored"
    )
    contracts: str = Field(
        "",
        description="Every route, command or message between parts of the software: its name, what is sent, what "
        "comes back, and its errors",
    )
    quickstart: str = Field("", description="The few commands with which somebody sets up, starts and tries the result")

    def check(self, managed: Collection[str] = (), parts: Collection[str] = ()) -> None:
        """`parts` are the folders of an application that each need at least one file, such as its pages."""
        paths = [normalise_path(m.path) for m in self.modules]
        if len(set(paths)) != len(paths):
            raise ValueError("Each module path may appear only once.")
        if missing := [p for p in parts if not any(path.startswith(f"{p}/") for path in paths)]:
            raise ValueError(
                f"No file is planned in {', '.join(f'{p}/' for p in missing)}. This application consists of "
                f"{', '.join(f'{p}/' for p in parts)}, and every part needs its files."
            )
        for module, path in zip(self.modules, paths, strict=True):
            check_product_path(path, managed)
            if path.endswith(".py") and not path.endswith("__init__.py") and not module.public_interface:
                raise ValueError(f"{path} has no public interface.")
            module.path = path
            module.uses = [u for u in map(normalise_path, module.uses) if u in paths and u != path]


Engineer = Literal["backend_engineer", "frontend_engineer", "database_engineer", "integration_engineer"]


class TaskProposal(_Proposal):
    key: str = Field(min_length=1, description="Short unique name: T1, T2 and so on")
    title: str = Field(min_length=3)
    description: str = Field(min_length=10)
    role: Engineer
    files: list[str] = Field(min_length=1, description="Source files this task creates or changes")
    depends_on: list[str] = Field(description="Keys of the tasks that must be finished first")


class MilestoneProposal(_Proposal):
    title: str
    tasks: list[TaskProposal] = Field(min_length=1)


class EngineeringPlan(_Proposal):
    milestones: list[MilestoneProposal] = Field(min_length=1)

    @property
    def tasks(self) -> list[TaskProposal]:
        return [t for m in self.milestones for t in m.tasks]

    def check(self, module_paths: set[str], uses: dict[str, list[str]] | None = None) -> None:
        """`uses` names the modules that each module imports. It decides the order where the plan disagrees."""
        keys = [t.key for t in self.tasks]
        if len(set(keys)) != len(keys):
            raise ValueError("Task keys must be unique.")
        merge_shared_files(self)
        order_by_imports(self, uses or {})
        order_packages_last(self)
        tasks = self.tasks
        keys = [t.key for t in tasks]
        for task in tasks:  # the pages and the tables have engineers of their own
            if (role := role_for(task.files[0])) != "backend_engineer":
                task.role = role
        owner: dict[str, str] = {}
        for task in tasks:
            for path in task.files:
                check_product_path(path)
                if path in owner:
                    raise ValueError(f"{path} belongs to both {owner[path]} and {task.key}. Give it to one task.")
                owner[path] = task.key
            unknown = set(task.depends_on) - set(keys)
            if unknown or task.key in task.depends_on:
                raise ValueError(f"{task.key} has invalid dependencies: {sorted(unknown) or 'itself'}.")
        missing = module_paths - set(owner)
        if missing:
            raise ValueError(f"No task creates these modules: {', '.join(sorted(missing))}.")
        execution_order({t.key: t.depends_on for t in tasks})


def _ordered(modules: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Files in the order in which they import each other, and Python's package files, which only expose them."""
    paths = [m["path"] for m in modules]
    uses = {m["path"]: [u for u in m.get("uses", []) if u in paths and u != m["path"]] for m in modules}
    try:
        files = execution_order(uses)
    except ValueError:  # the design imports in a circle, which the engineers have to resolve
        files = paths
    packages = [f for f in files if f.endswith("__init__.py")] if len(files) > 1 else []
    return [f for f in files if f not in packages] or packages, packages if len(packages) < len(files) else []


def role_for(path: str) -> Engineer:
    """Who writes a file of an application that has folders for its server, its pages and its tables."""
    if path.startswith("frontend/"):
        return "frontend_engineer"
    return "database_engineer" if path.startswith("database/") or path.endswith(".sql") else "backend_engineer"


def _task(number: int, title: str, owned: list[str], description: str) -> TaskProposal:
    proposal = TaskProposal(
        key=f"T{number}",
        title=title[:120],
        description=description[:2000].ljust(10, "."),
        role=role_for(owned[0]),
        files=owned[:1],
        depends_on=[f"T{n}" for n in range(1, number)],
    )
    proposal.files = owned  # can be more than a planning model may put into one task
    return proposal


def plan_for(modules: list[dict[str, Any]], *, parallel: bool = False) -> EngineeringPlan:
    """A plan without asking a model: one task for each module.

    With `parallel`, a task waits only for the modules that its own one imports, and otherwise for all before it.
    """
    files, packages = _ordered(modules)
    purposes = {m["path"]: f"{m['path']}: {m['purpose']}" for m in modules}
    tasks = [_task(n, f"Implement {f}", [f], purposes[f]) for n, f in enumerate(files, 1)]
    if parallel:
        uses = {m["path"]: m.get("uses", []) for m in modules}
        for n, (task, file) in enumerate(zip(tasks, files, strict=True)):
            task.depends_on = [f"T{files.index(u) + 1}" for u in files[:n] if u in uses[file]]
    if packages:  # package files come last and need no task of their own
        last = next((t for t in reversed(tasks) if t.files[0].endswith(".py")), tasks[-1])
        last.files = [*last.files, *packages]
        last.description += f"\n\nAlso write {', '.join(packages)}."
    # The order comes from `depends_on`, so the split changes only the grouping.
    parts = [tasks[n : n + _GROUP] for n in range(0, len(tasks), _GROUP)]
    titles = ["Implementation", *(f"Implementation, part {n}" for n in range(2, len(parts) + 1))]
    return EngineeringPlan(milestones=[MilestoneProposal(title=t, tasks=p) for t, p in zip(titles, parts, strict=True)])


def main_plan(modules: list[dict[str, Any]]) -> EngineeringPlan:
    """A single task for the main engineer."""
    files, packages = _ordered(modules)
    purposes = {m["path"]: m["purpose"] for m in modules}
    everything = "\n".join(f"- {f}: {purposes[f]}" for f in [*files, *packages])
    task = _task(
        1,
        "Write, run and test everything",
        [*files, *packages],
        f"Write all of these files, in this order:\n{everything}\n\n"
        "Nobody else works on this. Make sure that everything one file offers is really used where it is needed, and "
        "that the result works when its user starts it for the first time.",
    )
    return EngineeringPlan(milestones=[MilestoneProposal(title="Implementation", tasks=[task])])


def merge_shared_files(plan: EngineeringPlan) -> None:
    """Combine tasks that claim the same file, so that each file has exactly one owner.

    Planners often split one module by feature. That is harmless, and cheaper to repair here than to ask again.
    """
    tasks = plan.tasks
    group = {t.key: t.key for t in tasks}  # task -> the first task of its group

    def join(a: str, b: str) -> None:
        keep, drop = sorted((group[a], group[b]), key=list(group).index)
        for key in group:
            if group[key] == drop:
                group[key] = keep

    owner: dict[str, str] = {}
    for task in tasks:
        task.files = list(dict.fromkeys(normalise_path(f) for f in task.files))
        for file in task.files:
            join(owner.setdefault(file, task.key), task.key)

    # If B needs A, and C needs B, then joining A and C would make B wait for itself. B has to join them too.
    changed = True
    while changed:
        changed = False
        needs: dict[str, set[str]] = {g: set() for g in group.values()}
        for task in tasks:
            needs[group[task.key]] |= {group[d] for d in task.depends_on if d in group} - {group[task.key]}
        merged = {g for k, g in group.items() if k != g}
        for g in merged:
            after = _reachable(needs, g)
            between = next((n for n in needs if n != g and n in after and g in _reachable(needs, n)), None)
            if between:
                join(g, between)
                changed = True
                break

    by_key = {t.key: t for t in tasks}
    for task in tasks:
        target = by_key[group[task.key]]
        if target is not task:
            target.files = list(dict.fromkeys([*target.files, *task.files]))
            target.description = f"{target.description}\n\nAlso: {task.title}. {task.description}"
            target.depends_on += task.depends_on
    for task in tasks:
        needed = dict.fromkeys(group.get(d, d) for d in task.depends_on)
        own = task.key if any(k != g and g == task.key for k, g in group.items()) else None
        task.depends_on = [d for d in needed if d != own]
    for milestone in plan.milestones:
        milestone.tasks = [t for t in milestone.tasks if group[t.key] == t.key]
    plan.milestones = [m for m in plan.milestones if m.tasks]


def order_by_imports(plan: EngineeringPlan, uses: dict[str, list[str]]) -> None:
    """A module cannot be tested before the modules it imports exist, so their tasks come first."""
    owner = {f: t.key for t in plan.tasks for f in t.files}
    needs: dict[str, set[str]] = {t.key: set() for t in plan.tasks}
    for module, imported in uses.items():
        for other in imported:
            a, b = owner.get(module), owner.get(other)
            if a and b and a != b and a not in _reachable(needs, b):
                needs[a].add(b)
    for task in plan.tasks:
        planned = [d for d in task.depends_on if d not in needs or task.key not in _reachable(needs, d)]
        task.depends_on = list(dict.fromkeys([*sorted(needs[task.key]), *planned]))


def order_packages_last(plan: EngineeringPlan) -> None:
    """Write a package's __init__.py after its modules. It imports them, so before that nothing could be tested."""
    tasks = plan.tasks
    last = {t.key for t in tasks if all(f.endswith("__init__.py") for f in t.files)}
    through = {t.key: list(t.depends_on) for t in tasks}
    for task in tasks:
        if task.key not in last:
            # What the package task needed, this task may have needed through it.
            needed = [n for d in task.depends_on for n in (through[d] if d in last else [d])]
            task.depends_on = [d for d in dict.fromkeys(needed) if d not in last and d != task.key]
    for task in tasks:
        if task.key in last:
            folders = tuple(f.removesuffix("__init__.py") for f in task.files)
            inside = [t.key for t in tasks if t.key not in last and any(f.startswith(folders) for f in t.files)]
            task.depends_on = list(dict.fromkeys([*task.depends_on, *inside]))


def _reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    found: set[str] = set()
    queue = [start]
    while queue:
        new = graph[queue.pop()] - found
        found |= new
        queue += new
    return found


class Diagnosis(_Proposal):
    root_cause: str = Field(min_length=10)
    fault: Literal["implementation", "unit_test", "acceptance_test"]
    files: list[str] = Field(min_length=1, description="Files that must change")
    fix_instructions: str = Field(min_length=10)


class ReviewFinding(_Proposal):
    severity: Literal["low", "medium", "high", "critical"]
    category: Literal["correctness", "error_handling", "security", "data_integrity", "concurrency", "other"]
    path: str
    line: int | None
    message: str = Field(min_length=10, description="What goes wrong, and for which input")


class ReviewReport(_Proposal):
    findings: list[ReviewFinding]


class FindingStatus(_Proposal):
    number: int
    outcome: Literal["fixed", "mistaken", "still_present"]
    reason: str = Field(description="The code that proves it")


class ReviewFollowUp(_Proposal):
    findings: list[FindingStatus]


def normalise_path(path: str) -> str:
    return re.sub(r"/+", "/", path.strip().replace("\\", "/")).removeprefix("./")


def check_product_path(path: str, managed: Collection[str] = ()) -> None:
    """Planned files must be safe and must not claim files that belong to QA or to the platform."""
    from pathlib import Path

    try:
        resolve_in_workspace(Path.cwd(), path)
    except PolicyViolationError as exc:
        raise ValueError(exc.message) from exc
    if path.endswith("/") or "." not in path.rsplit("/", 1)[-1]:
        raise ValueError(f"{path} is a directory. List individual files.")
    folders, name = path.split("/")[:-1], path.rsplit("/", 1)[-1]
    if "tests" in folders or name.startswith("test_") or name == "conftest.py" or _TEST_FILE.search(name):
        raise ValueError(f"{path}: do not plan test files. Tests are added separately.")
    inside = path.split("/", 1)[1] if path.count("/") == 1 else path  # a part of the project has files of its own
    if path in {".gitignore", "README.md", *managed} or inside in managed:
        raise ValueError(f"{path} is managed by the platform. Do not plan it.")


def execution_order(dependencies: dict[str, list[str]]) -> list[str]:
    """Topological order, keeping the given order among independent items. Raises ValueError on a cycle."""
    order: list[str] = []
    remaining = dict(dependencies)
    while remaining:
        ready = next((k for k, deps in remaining.items() if not set(deps) & remaining.keys()), None)
        if ready is None:
            raise ValueError(f"These tasks depend on each other in a cycle: {', '.join(remaining)}.")
        order.append(ready)
        del remaining[ready]
    return order
