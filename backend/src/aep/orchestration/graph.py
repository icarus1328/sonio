"""The steps of a piece of work. What happens inside a step is decided by the agents, not by this graph."""

from collections.abc import Callable
from itertools import pairwise
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from aep.orchestration.lead import LeadNodes
from aep.orchestration.services import Services, State

Node = Callable[[State], State]

STAGES = {
    "prepare": "Preparing the workspace",
    "lead": "The lead and its agents are at work",
    "verify": "The verify agent checks the result",
    "report": "Writing the delivery report",
}


def build_graph(services: Services, checkpointer: BaseCheckpointSaver[Any], wrap: Callable[[str, Node], Node]) -> Any:
    nodes = LeadNodes(services)
    graph = StateGraph(State)
    for name in STAGES:
        graph.add_node(name, wrap(name, getattr(nodes, name)))  # type: ignore[call-overload]
    for a, b in pairwise([START, *STAGES, END]):
        graph.add_edge(a, b)
    return graph.compile(checkpointer=checkpointer)
