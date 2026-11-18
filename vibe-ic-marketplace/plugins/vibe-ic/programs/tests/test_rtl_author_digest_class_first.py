"""The runner's RTL-authoring hand-off renders the IC Expert DB digest CLASS-FIRST.

`_stage_author_knowledge_digests` wrote `phase2/stage1/ic_expert_db.md` without
the design's registered class, so a profiled class got unconfined lexical hits.
Measured on a crypto-accelerator hand-off: five register-bus / CDC /
clock-divider entries and no entry of the class's own profile. The registered
class now selects the candidate entries (#2094); a class with no profile keeps
the lexical ranking.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))

import design_one_shot_runner as R  # noqa: E402
import ic_expert_db_query as Q  # noqa: E402

PROSE = ("A memory-mapped block on an APB register bus: read and write strobes, "
         "an error flag for unmapped addresses, a clock divider tick, and a "
         "hash compression datapath that processes message blocks.\n")
_L_DOCS = {
    "L1_SPEC.json": {"fields": {"top_module": "demo_top"}},
    "L3_CMD_PROTOCOL.json": {"no_opcodes_in_input": True},
    "L6_CONTROL_LOGIC.json": {"fields": {}},
    "L8_RTL_CONSTANTS.json": {"fields": {}},
}


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "input" / "docs").mkdir(parents=True)
    (proj / "input" / "docs" / "L2.md").write_text(PROSE)
    (proj / "phase1" / "generated_docs").mkdir(parents=True)
    for name, body in _L_DOCS.items():
        (proj / "phase1" / "generated_docs" / name).write_text(json.dumps(body))
    return proj


def _digest_classes(proj: Path) -> set:
    text = (proj / "phase2" / "stage1" / "ic_expert_db.md").read_text()
    return set(re.findall(r"^- \*\*\[([^\]]+)\]\*\*", text, re.M))


def test_a_profiled_class_confines_the_runner_digest(tmp_path):
    allowed = set(Q.registered_class_profile("crypto_accelerator")["db_classes"])
    proj = _project(tmp_path)
    R._stage_author_knowledge_digests(proj)
    unconfined = _digest_classes(proj)
    assert unconfined - allowed, (
        "premise: the prose alone must pull out-of-class entries, or this test "
        "cannot tell confinement from coincidence")
    R._stage_author_knowledge_digests(proj, ic_class="crypto_accelerator")
    confined = _digest_classes(proj)
    assert confined and confined <= allowed, confined


def test_an_unprofiled_class_keeps_the_lexical_digest(tmp_path):
    proj = _project(tmp_path)
    R._stage_author_knowledge_digests(proj)
    before = (proj / "phase2" / "stage1" / "ic_expert_db.md").read_text()
    R._stage_author_knowledge_digests(proj, ic_class="unknown_protocol_class")
    assert (proj / "phase2" / "stage1" / "ic_expert_db.md").read_text() == before


def test_step_rtl_gen_hands_its_class_to_the_digest(tmp_path, monkeypatch):
    seen = []
    original = R._stage_author_knowledge_digests

    def spy(project, **kwargs):
        seen.append(kwargs.get("ic_class"))
        return original(project, **kwargs)

    monkeypatch.setattr(R, "_stage_author_knowledge_digests", spy)
    R.step_rtl_gen(_project(tmp_path), "crypto_accelerator")
    assert seen == ["crypto_accelerator"]
