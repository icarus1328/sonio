import re
from pathlib import Path

import pytest

from aep.agents.loop import fit_context
from aep.agents.roles import ROLES
from aep.agents.skills import GUIDES, Activity, guide_for, instructions_with
from aep.model_runtime.types import Message
from aep.tools.toolbox import SPECS

SOURCES = Path(__file__).resolve().parents[2] / "shared/skills/superpowers"


@pytest.mark.parametrize("activity", GUIDES)
def test_guides_are_short_and_fit_what_agents_can_do(activity):
    guide = GUIDES[activity]
    assert len(guide.text) <= 1700
    impossible = r"human partner|superpowers:|\bgit\b|\bnpm\b|subagent|delete|start over|ask (your|the) user"
    assert not re.search(impossible, guide.text, re.IGNORECASE)
    roles = {r.role: r for r in ROLES}
    mentioned = {t for t in SPECS if "_" in t and t in guide.text}
    assert guide.uses_tools == bool(roles[guide.roles[0]].tools)
    for role in guide.roles:
        assert mentioned <= set(roles[role].tools)


def test_guides_come_from_a_documented_skill():
    assert "MIT License" in (SOURCES / "LICENSE").read_text()
    overview = (SOURCES / "README.md").read_text("utf-8")
    for guide in GUIDES.values():
        assert (SOURCES / "original" / guide.skill / "SKILL.md").is_file() and f"`{guide.skill}`" in overview


def test_the_role_comes_first_and_the_guide_is_never_shortened():
    assert instructions_with("Role.", None) == "Role."
    text = instructions_with("Role.", guide_for(Activity.DIAGNOSE))
    assert text.startswith("Role.\n\n") and GUIDES[Activity.DIAGNOSE].text in text
    messages = [Message("system", text), Message("user", "task")]
    messages += [Message("tool", "x" * 5000) for _ in range(20)]
    fit_context(messages, 3000)
    assert messages[0].content == text


def test_activities_without_a_fitting_skill_have_no_guide():
    without = {Activity.ANALYSE, Activity.SETUP, Activity.REPAIR, Activity.FOLLOW_UP, Activity.TRIAL}
    assert {a for a in Activity if guide_for(a) is None} == without
