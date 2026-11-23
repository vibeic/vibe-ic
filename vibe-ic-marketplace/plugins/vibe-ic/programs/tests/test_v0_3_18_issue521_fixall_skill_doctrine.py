"""#521 codified "fix everything into the plugin" into the user-facing skills
so every user inherits it. The owner retired that wording on 2026-11-05
(982c6c5bff "docs: retire obsolete repository policy workflows") and the
2026-11-13/14 rulings replaced it: the fix goes to its OWNER (the design, the
local tool fork or the plugin), a design-specific fix stays in the design, and
a superseded rule stays superseded. The "two consecutive zero-backlog
clean-room rounds" stop condition was a self-imposed gate and is gone; the
loops now stop when the requested work is complete or an external dependency
blocks it.

This module pins the doctrine the skills carry NOW, so a later edit cannot
silently drop it or restore the retired one.
"""
import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent.parent
SKILLS = PLUGIN / "skills"

_BACKLOG = SKILLS / "community-backlog-submit" / "SKILL.md"
_CAPTURE = SKILLS / "benchmark-enhancement-capture" / "SKILL.md"
_CORE = SKILLS / "core-agent-loop" / "SKILL.md"
_FIELD = SKILLS / "field-agent-loop" / "SKILL.md"

def _read(p: Path) -> str:
    assert p.is_file(), f"missing skill: {p}"
    return p.read_text(errors="replace")


def _norm(text: str) -> str:
    """Collapse whitespace so a doctrine phrase matches regardless of prose
    line-wrapping (markdown wraps the same sentence across lines)."""
    return re.sub(r"\s+", " ", text)


def test_both_user_facing_skills_route_the_fix_to_its_owner():
    """Both skills route a fix to the component responsible for it."""
    assert "Distinguish a design error, a local tool defect, and a plugin defect. Fix the responsible one." \
        in _norm(_read(_CAPTURE))
    assert "Distinguish a design error, a local native-tool defect, and a plugin or MCP defect. " \
        "Fix the responsible one" in _norm(_read(_BACKLOG))


def test_the_retired_zero_backlog_round_gate_stays_retired():
    """The retired zero-backlog-rounds gate stays retired; superseded rules stay superseded."""
    for skill in (_CAPTURE, _BACKLOG, _CORE, _FIELD):
        assert "zero-backlog clean-room rounds" not in _norm(_read(skill)), skill.name
    assert "superseded instructions stay superseded" in _norm(_read(_CAPTURE))


def test_capture_is_general_and_a_design_fix_stays_in_the_design():
    """Capture is general and no-cheating; a design-specific fix stays in the design."""
    for skill in (_CAPTURE, _CORE):
        text = _norm(_read(skill))
        assert "general and no-cheating" in text, skill.name
        assert "A design-specific fix belongs in that design, not in the product." in text, skill.name


def test_loops_stop_on_the_requested_work():
    """Each loop stops on the requested work, not on a self-imposed round count."""
    assert "Stop when the requested work is complete or when a concrete external dependency " \
        "prevents further progress." in _norm(_read(_CORE))
    assert "continue until the requested work is complete" in _norm(_read(_FIELD))
