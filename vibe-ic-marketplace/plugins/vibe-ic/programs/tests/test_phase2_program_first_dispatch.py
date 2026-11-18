"""Phase 2 author hand-off for specs without a deterministic producer."""
import json
import sys
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import design_one_shot_runner as p2  # noqa: E402

FSM_SPEC = {
    "module": "chip_top", "kind": "moore_comb",
    "input": "in", "state_in": "state", "next_state_out": "next_state", "output": "out",
    "encoding": {"A": 0, "B": 1, "C": 2, "D": 3},
    "transitions": {"A": {"0": "A", "1": "B"}, "B": {"0": "C", "1": "B"},
                    "C": {"0": "A", "1": "D"}, "D": {"0": "C", "1": "B"}},
    "outputs": {"A": 0, "B": 0, "C": 0, "D": 1},
}
VEC_SPEC = {"module": "chip_top", "op": "reverse", "chunk": 8,
            "inputs": [{"name": "in", "width": 32}],
            "outputs": [{"name": "out", "width": 32}]}


def _proj(tmp, spec=None, rel="phase2/stage1/rtl_spec.json"):
    proj = Path(tmp) / "demo"
    if spec is not None:
        p = proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(spec))
    else:
        proj.mkdir(parents=True, exist_ok=True)
    return proj


def _assert_typed_author_handoff(project):
    result = p2.step_rtl_gen(project, ic_class="digital-combinational-primitive")
    assert result.status == "PASS_WITH_WAIVERS", result.detail
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert "deterministic_generator" not in result.extras
    assert (project / "phase2/stage1/fallback_skill.md").is_file()
    assert not result.output_files
    assert not (project / "phase2/stage1/rtl").exists()
    assert not list(project.rglob("*.sv"))
    assert not list(project.rglob("*.v"))


def test_fsm_spec_generates_deterministically(tmp_path):
    # Deterministic typed FSM dispatch was withdrawn by Leader ruling 2026-11-18.
    _assert_typed_author_handoff(_proj(tmp_path, FSM_SPEC))


def test_vector_spec_generates_deterministically(tmp_path):
    # Deterministic typed vector dispatch was withdrawn by Leader ruling 2026-11-18.
    _assert_typed_author_handoff(_proj(tmp_path, VEC_SPEC))


def test_no_spec_falls_through(tmp_path):
    proj = _proj(tmp_path, None)
    res = p2.step_rtl_gen(proj, ic_class="__no_such_class__")
    assert res.status == "PASS_WITH_WAIVERS", res
    assert res.extras["fallback_skill"] == "spec-to-rtl"
    assert "deterministic_generator" not in res.extras
    assert not res.output_files
    assert not list(proj.rglob("*.sv"))



def test_non_derivable_spec_falls_through(tmp_path):
    proj = _proj(tmp_path, {"module": "chip_top", "description": "a complex datapath"})
    res = p2.step_rtl_gen(proj, ic_class="__no_such_class__")
    assert res.status == "PASS_WITH_WAIVERS", res
    assert res.extras["fallback_skill"] == "spec-to-rtl"
    assert "deterministic_generator" not in res.extras
    assert not res.output_files
    assert not list(proj.rglob("*.sv"))



def test_input_dir_spec_location_also_works(tmp_path):
    # Deterministic typed FSM dispatch was withdrawn by Leader ruling 2026-11-18.
    _assert_typed_author_handoff(_proj(tmp_path, FSM_SPEC, rel="input/rtl_spec.json"))
