"""The workflow graph. Edges are chosen by code from recorded state, never by a model."""

from collections.abc import Callable
from itertools import pairwise
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from aep.orchestration.delivery import DeliveryNodes
from aep.orchestration.engineering import EngineeringNodes
from aep.orchestration.planning import PlanningNodes
from aep.orchestration.services import Services, State
from aep.orchestration.team import TeamNodes
from aep.orchestration.trial import TrialNodes

Node = Callable[[State], State]

STAGES = {
    "prepare": "Preparing the workspace",
    "requirements": "Analysing requirements",
    "architecture": "Designing the architecture",
    "environment": "Setting up the environment",
    "plan": "Planning the work",
    "approve_plan": "Checking plan approval",
    "dispatch": "Choosing the next task",
    "implement": "Implementing",
    "verify": "Verifying",
    "repair": "Repairing",
    "team": "Several agents work at the same time",
    "review": "Reviewing",
    "address_review": "Addressing review findings",
    "trial": "Trying out the program",
    "fix_trial": "Fixing what did not work",
    "final_verify": "Final verification",
    "report": "Writing the delivery report",
}


def build_graph(services: Services, checkpointer: BaseCheckpointSaver[Any], wrap: Callable[[str, Node], Node]) -> Any:
    engineering = EngineeringNodes(services)
    planning = PlanningNodes(services, engineering)
    delivery = DeliveryNodes(services, engineering)
    trial = TrialNodes(services, engineering)
    team = TeamNodes(services, engineering)
    nodes: dict[str, Node] = {}
    for name in STAGES:
        owner = next(o for o in (planning, engineering, team, delivery, trial) if hasattr(o, name))
        nodes[name] = getattr(owner, name)

    graph = StateGraph(State)
    for name, node in nodes.items():
        graph.add_node(name, wrap(name, node))  # type: ignore[call-overload]
    sequence = [START, "prepare", "requirements", "architecture", "environment", "plan", "approve_plan", "dispatch"]
    for a, b in pairwise(sequence):
        graph.add_edge(a, b)
    graph.add_conditional_edges("dispatch", engineering.after_dispatch, ["implement", "team", "review"])
    graph.add_edge("team", "review")
    graph.add_edge("implement", "verify")
    graph.add_conditional_edges("verify", engineering.after_verify, ["dispatch", "repair"])
    graph.add_edge("repair", "verify")
    graph.add_conditional_edges("review", delivery.after_review, ["address_review", "trial"])
    graph.add_edge("address_review", "trial")
    graph.add_conditional_edges("trial", trial.after_trial, ["fix_trial", "final_verify"])
    graph.add_edge("fix_trial", "trial")
    graph.add_edge("final_verify", "report")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer)
