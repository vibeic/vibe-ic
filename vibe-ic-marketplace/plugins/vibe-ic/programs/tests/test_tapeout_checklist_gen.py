#!/usr/bin/env python3
"""Tests for tapeout_checklist_gen.py (v1.6.36 — Step 33 derived inventory)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = (Path(__file__).resolve().parent.parent / "tapeout_checklist_gen.py")


def _run(project: Path):
    return subprocess.run(
        [sys.executable, str(PROG), str(project)],
        capture_output=True, text=True,
    )


def test_emits_skeleton_with_all_blockers_missing(tmp_path):
    """Bare project → BLOCKER_MISSING verdict + 0/N blockers present."""
    r = _run(tmp_path)
    assert r.returncode == 0
    out = tmp_path / "reports/audit/tapeout_checklist.json"
    assert out.is_file()
    payload = json.loads(out.read_text())
    assert payload["verdict"] == "BLOCKER_MISSING"
    assert payload["summary"]["blockers_present"] == 0
    assert payload["summary"]["blockers_total"] >= 5


def test_detects_present_blockers(tmp_path):
    """Stage some blocker artefacts → blockers_present > 0."""
    (tmp_path / "phase3/stage4/gds").mkdir(parents=True)
    (tmp_path / "phase3/stage4/gds/chip_top.gds").write_bytes(b"FAKEGDS")
    (tmp_path / "phase2/stage2/synth").mkdir(parents=True)
    (tmp_path / "phase2/stage2/synth/netlist.v").write_text("module x; endmodule\n")
    r = _run(tmp_path)
    assert r.returncode == 0
    payload = json.loads(
        (tmp_path / "reports/audit/tapeout_checklist.json").read_text())
    assert payload["summary"]["blockers_present"] >= 2
    items = {it["name"]: it for it in payload["items"]}
    assert items["gds"]["present"] is True
    assert items["netlist"]["present"] is True


def test_includes_open_waivers(tmp_path):
    """waivers.json entries surface in output as reviewer_todo."""
    (tmp_path / "waivers.json").write_text(json.dumps({
        "waived_steps": [{
            "id": 23, "ticket": "TEST-IR-DROP",
            "reason": "IR drop tool unavailable",
        }],
    }))
    r = _run(tmp_path)
    assert r.returncode == 0
    payload = json.loads(
        (tmp_path / "reports/audit/tapeout_checklist.json").read_text())
    assert "23" in payload["open_waivers"]
    assert any("TEST-IR-DROP" in t for t in payload["reviewer_todo"])


def test_advisory_items_counted_separately(tmp_path):
    """Advisory items (e.g. ir_drop, em) don't block but are counted."""
    (tmp_path / "reports/phase3").mkdir(parents=True)
    (tmp_path / "reports/phase3/ir_drop.rpt").write_text("openroad ir drop\n")
    r = _run(tmp_path)
    payload = json.loads(
        (tmp_path / "reports/audit/tapeout_checklist.json").read_text())
    assert payload["summary"]["advisory_items_present"] >= 1


def test_vacuous_pass_when_project_missing():
    """Non-existent project → exit 2 (VACUOUS_PASS)."""
    r = subprocess.run(
        [sys.executable, str(PROG), "/no/such/path"],
        capture_output=True, text=True,
    )
    assert r.returncode == 2


# ---------------------------------------------------------------------------
# vibe-ic#562 — the PREMISE the verdict rests on, which nothing was guarding
# ---------------------------------------------------------------------------

def _checklist_items():
    """The module's own constant, loaded the way the program sees it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("tcg_premise", PROG)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tcg_premise"] = mod
    spec.loader.exec_module(mod)
    return mod._CHECKLIST_ITEMS


def test_the_blocker_list_is_not_empty():
    """`verdict = "READY_FOR_TAPEOUT" if blockers_present == blockers_total`.

    With an empty blocker list that is `0 == 0` — an empty project would declare
    itself ready to tape out. Today it cannot happen, but not because any code
    says so: `_CHECKLIST_ITEMS` is a module constant that HAPPENS to be non-empty.
    Refactor it to load from a config, or downgrade every blocker to advisory, and
    the most consequential vacuous PASS in this flow appears with no test failing.

    Asserts the PREMISE, not the behaviour — the same reason
    `test_fmeda_readjudication` asserts that `dc_verdict(0.0, None)` really does
    pass zero. A verdict resting on a data structure needs that structure held.
    """
    blockers = [i for i in _checklist_items() if i[2] == "blocker"]
    assert blockers, (
        "the checklist declares no blocker rows, so blockers_total is 0 and "
        "`blockers_present == blockers_total` is vacuously true — every project, "
        "including an empty one, would report READY_FOR_TAPEOUT")


def test_an_empty_project_is_not_ready_for_tapeout(tmp_path):
    """The consequence, end to end, so the premise test cannot be satisfied by a
    constant nobody reads."""
    r = _run(tmp_path)
    # stdout carries the SUMMARY (verdict / counts / out-path); the full report
    # with `summary` and `items` is the file `out` names. Asserting on both, so
    # the two cannot drift apart — the summary is what an operator reads and the
    # file is what the next gate consumes.
    head = json.loads(r.stdout[r.stdout.index("{"):])
    assert head["verdict"] == "BLOCKER_MISSING", head["verdict"]
    assert head["blockers_total"] > 0, "no blocker rows: 0 == 0 would be READY"
    assert head["blockers_present"] == 0
    rep = json.loads(Path(head["out"]).read_text())
    assert rep["verdict"] == head["verdict"]
    assert rep["summary"]["blockers_total"] == head["blockers_total"]


@pytest.mark.parametrize("reports", ["canonical", "legacy", "both", "absent"])
def test_sta_inventory_follows_canonical_output_and_retains_legacy(tmp_path, reports):
    """Inventory the declared report; presence does not replace STA signoff."""
    import yaml
    from programs.tests._hostpaths import require_repo

    flow = yaml.safe_load(require_repo(
        "vibe-ic-marketplace", "plugins", "vibe-ic", "flow",
        "phase1_phase2_phase3.yaml").read_text())
    step = next(row for row in flow["steps"] if str(row["id"]) == "23")
    canonical = "phase3/stage3/sta/post_route_timing.rpt"
    assert canonical in step["required_outputs"]
    legacy = {
        "sta_report": "phase3/stage3/pnr/sta.rpt",
        "sta_rigor": "phase3/stage3/pnr/post_route_timing.rpt",
    }
    if reports in ("canonical", "both"):
        report = tmp_path / canonical
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("slack (VIOLATED) -0.2\n")
    if reports in ("legacy", "both"):
        for path in legacy.values():
            report = tmp_path / path
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("legacy timing inventory\n")

    result = _run(tmp_path)
    assert result.returncode == 0
    payload = json.loads((tmp_path / "reports/audit/tapeout_checklist.json").read_text())
    items = {item["name"]: item for item in payload["items"]}
    for name, old_path in legacy.items():
        item = items[name]
        expected = (canonical if reports in ("canonical", "both")
                    else old_path if reports == "legacy" else None)
        assert item["path"] == expected
        assert item["present"] is (reports != "absent")
        if expected:
            assert item["pattern"] == expected
            assert item["size_bytes"] == (tmp_path / expected).stat().st_size
    assert items["sta_report"]["severity"] == "blocker"
    assert items["sta_rigor"]["gate"] == "sta_signoff_rigor_check"
    assert items["sta_rigor"]["presence_is_pass"] is False
    assert payload["gate_references"]["sta_rigor"] == "sta_signoff_rigor_check"
    assert payload["verdict"] == "BLOCKER_MISSING"


@pytest.mark.parametrize('legacy_present', [False, True])
def test_inventory_reads_native_release_views_and_signoff_reports(tmp_path, legacy_present):
    native = {
        'gds': 'phase3/stage5/release/gds/neutral_chip.gds',
        'netlist': 'phase3/stage5/release/nl/neutral_chip.nl.v',
        'post_route_def': 'phase3/stage5/release/def/neutral_chip.def',
        'sta_report': 'steps/post_route_timing_repair/openroad_stapostpnr/summary.rpt',
        'drc_report': 'steps/final_physical_verification/magic_drc/reports/drc.magic.rpt',
        'lvs_report': 'steps/final_physical_verification/netgen_lvs/reports/lvs.netgen.rpt',
        'foundry_mask_spec': 'phase3/stage5/release/mask_spec.json',
        'foundry_wat_plan': 'phase3/stage5/release/wat_plan.json',
        'foundry_corner_kit': 'phase3/stage5/release/corner_test_vectors.json',
    }
    for rel in native.values():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({'PENDING_FOUNDRY_owner_data': 'provider response needed'})
                     if f.suffix == '.json' else 'Native artifact; inventory presence is not signoff acceptance.\n')
    if legacy_present:
        for name, pattern, _, _ in _checklist_items():
            if name in native:
                f = tmp_path / pattern.replace('*', 'legacy')
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text('Retained legacy artifact.\n')
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    payload = json.loads((tmp_path / 'reports/audit/tapeout_checklist.json').read_text())
    items = {item['name']: item for item in payload['items']}
    for name, rel in native.items():
        assert items[name]['present'], (name, items[name])
        assert items[name]['path'] == rel
    assert items['sta_rigor']['path'] == native['sta_report']
    assert items['sta_rigor']['presence_is_pass'] is False
    assert items['lvs_report']['gate'] == 'lvs_tapeout_signoff_check'
    assert payload['summary']['blockers_present'] == 9
    assert payload['summary']['blockers_missing'] == 1
    assert len(payload['pending_foundry_items']) == 3
    assert all('phase3/stage5/release/' in x for x in payload['pending_foundry_items'])
    assert items['fpga_attestation']['present'] is False
    assert payload['verdict'] == 'BLOCKER_MISSING'
