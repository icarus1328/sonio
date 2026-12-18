import re
from pathlib import Path

import pytest

from aep.agents.loop import fit_context
from aep.agents.roles import ROLES
from aep.agents.skills import GUIDES, Activity, activity_of, guide_for, instructions_with
from aep.model_runtime.types import Message
from aep.tools.toolbox import SPECS

SOURCES = Path(__file__).resolve().parents[2] / "shared/skills/superpowers"


@pytest.mark.parametrize("activity", GUIDES)
def test_guides_fit_what_agents_can_do(activity):
    guide = GUIDES[activity]
    impossible = r"human partner|superpowers:|ask (your|the) user|start over"  # nobody answers, and work is kept
    assert not re.search(impossible, guide.text, re.IGNORECASE)
    roles = {r.role: r for r in ROLES}
    mentioned = {t for t in SPECS if "_" in t and t in guide.text}
    for role in guide.roles:
        assert mentioned <= set(roles[role].tools) and activity_of(role) is activity


def test_guides_come_from_documented_skills():
    assert "MIT License" in (SOURCES / "LICENSE").read_text()
    overview = (SOURCES / "README.md").read_text("utf-8")
    for guide in GUIDES.values():
        for skill in guide.skill.split(", "):
            assert (SOURCES / "original" / skill / "SKILL.md").is_file() and f"`{skill}`" in overview


def test_the_role_comes_first_and_the_guide_is_never_shortened():
    assert instructions_with("Role.", None) == "Role."
    text = instructions_with("Role.", guide_for(Activity.DIAGNOSE))
    assert text.startswith("Role.\n\n") and GUIDES[Activity.DIAGNOSE].text in text
    messages = [Message("system", text), Message("user", "task")]
    messages += [Message("tool", "x" * 5000) for _ in range(20)]
    fit_context(messages, 3000)
    assert messages[0].content == text


def test_every_agent_has_a_working_method():
    assert all(guide_for(a) for a in Activity)
    assert activity_of("lead") is Activity.LEAD and activity_of("own_1") is Activity.IMPLEMENT
