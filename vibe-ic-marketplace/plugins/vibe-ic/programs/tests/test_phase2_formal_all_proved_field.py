"""tests/test_phase2_formal_all_proved_field.py — REWRITTEN for #440.

HISTORY: v1.6.53 introduced (and this file used to pin) a derivation
where `all_proved` was COMPUTED from the simulation verdict
(vectors_passed == vectors_total, or verdict == PASS). ORGANIC-20260606
#440 identified that doctrine as the root cause of "formal is a
re-label of the sim verdict": a TB run is not a proof, so `all_proved`
may only ever be written by an actual proof tool (SymbiYosys).

This file now pins the INVERSE contract:
  * the runner source carries NO sim→all_proved derivation;
  * no placeholder .sby (the old one referenced nonexistent rtl/*.sv
    and an `assertions_l3` top no class generates);
  * applicable unauthored work emits an INCOMPLETE request with exact IDs and
    a real formal-verify route, never a skip;
  * an existing (AI-authored, real-proof) results.json is not clobbered;
  * step 5 is not a platform/open-source capability gap while sby/yosys ship.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROGRAMS = Path(__file__).resolve().parent.parent
_SRC = (PROGRAMS / "design_one_shot_runner.py").read_text()


def _without_formal_deck(tmp_path):
    from flow_native_adapters import Commands, formal

    out = tmp_path / "formal-row"
    out.mkdir()
    commands = Commands(out)
    result = formal(tmp_path, out, {"properties": ["absent.sby"]}, commands)
    assert not commands.records
    assert result["ran"] is False and result["exit_code"] is None
    assert "has not emitted a native formal .sby input" in result["detail"]
    return result


def test_no_sim_to_all_proved_derivation_in_runner(tmp_path):
    sim = tmp_path / "phase2/stage2/sim/results.json"
    sim.parent.mkdir(parents=True)
    sim.write_text(json.dumps({"verdict": "PASS", "vectors_passed": 4, "vectors_total": 4}))
    result = _without_formal_deck(tmp_path)
    assert not result["metrics"]
    assert not list(tmp_path.rglob("*.sby"))
    assert list(tmp_path.rglob("results.json")) == [sim]


def test_no_placeholder_sby():
    assert "prep -top assertions_l3" not in _SRC
    assert "formal task placeholder" not in _SRC


def test_formal_authoring_request_carries_real_fallback_not_skip(tmp_path):
    from flow_native_adapters import Commands, formal

    rtl = tmp_path / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = a; endmodule\n")
    out = tmp_path / "formal-row"
    out.mkdir()
    result = formal(tmp_path, out, {"top": "unit"}, Commands(out))
    request = json.loads((out / "formal_authoring.json").read_text())
    assert request["verdict"] == "INCOMPLETE"
    assert request["unresolved_obligations"]
    skill = request["fallback_skill"]
    assert (PROGRAMS.parent / "skills" / skill / "SKILL.md").is_file()
    assert result["ran"] is False


def test_existing_real_results_not_clobbered(tmp_path):
    record = tmp_path / "phase2/stage1/formal/results.json"
    record.parent.mkdir(parents=True)
    recorded = b'{"verdict":"FAIL","counterexample":"formal counterexample"}\n'
    record.write_bytes(recorded)
    _without_formal_deck(tmp_path)
    assert record.read_bytes() == recorded
    assert sorted(record.parent.iterdir()) == [record]


def test_issue1974_runner_never_replaces_formal_failure_with_skip(tmp_path):
    from flow_native_adapters import Commands, formal

    rtl = tmp_path / "unit.sv"
    rtl.write_text("module unit(input a); always @* assert(a); endmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text("[options]\nmode bmc\ndepth 1\ntimeout 15\n[engines]\n"
                    "smtbmc z3\n[script]\nread_verilog -formal -sv unit.sv\n"
                    "prep -top unit\n[files]\nunit.sv\n")
    out = tmp_path / "formal-row"
    out.mkdir()
    result = formal(tmp_path, out, {"top": "unit", "properties": [str(deck)]}, Commands(out))
    assert result["ran"] is True
    assert [step["status"] for step in result["native_steps"]
            if step["name"].startswith("SymbiYosys.")] == ["FAIL"], result
    assert not list(tmp_path.rglob("formal_not_run.json"))


def test_registry_has_assertion_fallback():
    """Every class carries an assertion fallback, and it must be a REAL skill.

    This used to pin the literal "assertion-gen" for all 13 classes. That skill
    is recorded under `deprecated_skills` in skills/_classification.json, so
    the pin was holding the registry to a name the tree deliberately removed.
    The requirement it was protecting -- every class states where assertion
    work goes -- is kept and strengthened.
    """
    reg = json.loads((PROGRAMS / "ic_class_registry.json").read_text())
    skills_dir = PROGRAMS.parent / "skills"
    deprecated = json.loads((skills_dir / "_classification.json").read_text()
                            ).get("deprecated_skills", {}).get("skills", [])
    assert reg["classes"], "registry must list classes"
    for c in reg["classes"]:
        skill = c.get("assertion_fallback_skill")
        assert skill, f"{c['name']}: no assertion_fallback_skill"
        assert (skills_dir / skill).is_dir(), (
            f"{c['name']}: assertion_fallback_skill {skill!r} does not ship")
        assert skill not in deprecated, (
            f"{c['name']}: assertion_fallback_skill {skill!r} is DEPRECATED")
