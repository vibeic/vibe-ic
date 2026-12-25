"""A functional ATE pattern never ships 'z' on a chip input (SPM-DFT 2026-11-21).

The SPM-DFT functional benches leave scan_enable / scan_in undriven, and the
shipped .vec.gz carried 'z' on both in every row: a tester applying them floats
scan enable and every output reads X. An input the bench leaves 'z' ships its
L20 test_mode functional value; a scan data input without one ships 0 by the
recorded convention; any other undriven input refuses the conversion."""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ate_pattern_gen as ATE  # noqa: E402

VCD = """$timescale 1ps $end
$scope module chip $end
$var wire 1 ! clk $end
$var wire 1 " scan_enable $end
$var wire 1 # scan_in $end
$var wire 1 $ p $end
$upscope $end
$enddefinitions $end
#0
0!
z"
z#
x$
#10
1!
1$
#20
0!
"""
PORTS = [{"name": n, "direction": "input"} for n in ("clk", "scan_enable", "scan_in")] + \
        [{"name": "p", "direction": "output"}]


def _write(tmp_path, levels):
    vcd = tmp_path / "t.vcd"
    vcd.write_text(VCD)
    vec = tmp_path / "t.vec.gz"
    head = ATE.write_pattern(vcd, "chip", PORTS, vec, undriven_levels=levels)
    rows = gzip.decompress(vec.read_bytes()).decode().split("\n") if vec.exists() else []
    return head, [r for r in rows if r]


def _l20(project, fields):
    path = project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fields": fields}))


def test_an_undriven_pin_with_a_declared_level_ships_that_level(tmp_path):
    _l20(tmp_path, {"test_mode": {"functional_values": {"scan_enable": 0, "scan_in": 1}},
                    "scan_chains": [{"scan_in": "scan_in"}]})
    levels = ATE.undriven_input_levels(tmp_path)
    assert levels["scan_enable"] == {"level": 0, "basis": "L20 test_mode.functional_values"}
    assert levels["scan_in"]["level"] == 1  # a declared level wins over the convention
    head, rows = _write(tmp_path, levels)
    assert head["status"] == "WROTE"
    assert [r.split()[1] for r in rows] == ["0_0_1", "1_0_1", "0_0_1"]
    assert not any("z" in r.split()[1] for r in rows)
    assert head["undriven_inputs"]["scan_enable"] == {
        "level": 0, "basis": "L20 test_mode.functional_values", "rows": 3}


def test_an_undriven_scan_in_without_a_declared_level_ships_0_by_the_named_convention(tmp_path):
    _l20(tmp_path, {"test_mode": {"functional_values": {"scan_enable": 0}},
                    "scan_chains": [{"scan_in": "scan_in", "scan_enable": "scan_enable"}]})
    levels = ATE.undriven_input_levels(tmp_path)
    assert levels["scan_in"] == {"level": 0, "basis": "convention " + ATE.CONVENTION}
    head, rows = _write(tmp_path, levels)
    assert [r.split()[1] for r in rows] == ["0_0_0", "1_0_0", "0_0_0"]
    assert head["undriven_inputs"]["scan_in"]["basis"] == \
        "convention flow/rtl_conventions.json#scan_data_input_low"
    table = json.loads((Path(ATE.__file__).resolve().parents[1] / "flow/rtl_conventions.json").read_text())
    assert "scan data input" in table["scan_data_input_low"]["convention"]


def test_an_undriven_input_with_no_declared_level_refuses_with_the_pin_named(tmp_path):
    _l20(tmp_path, {"test_mode": {"functional_values": {"scan_enable": 0}}})
    head, _rows = _write(tmp_path, ATE.undriven_input_levels(tmp_path))
    assert head["status"] == "REFUSED"
    assert head["undriven_input"] == "scan_in"
    assert "'scan_in'" in head["reason"] and "'z'" in head["reason"]
    assert not (tmp_path / "t.vec.gz").exists()
    # Without any declared level the first undriven input refuses, never ships 'z'.
    head, _ = _write(tmp_path, {})
    assert head["status"] == "REFUSED" and head["undriven_input"] == "scan_enable"


def test_the_shipped_pattern_replay_is_not_measured_when_a_pattern_was_refused_for_an_undriven_pin(
        tmp_path, monkeypatch):
    import ate_pattern_replay as R
    refused = {"case": "case_3", "reason": "input 'scan_in' is undriven", "undriven_input": "scan_in"}
    monkeypatch.setattr(R, "_shipped_patterns", lambda *a, **k: (
        {"patterns": [{"case": "x"}], "not_converted": [refused], "excluded": []}, [], None))
    out = R.run(tmp_path, tmp_path, state={}, config={})
    assert out["status"] == "NOT_MEASURED" and "'scan_in'" in out["detail"]


def test_documents_a_bus_functional_value_is_not_replicated_into_every_bit(tmp_path):
    # (reviewer rev-shipreplay) L20 declares mode = 1 (2'b01). Replacing each
    # 'z' bit by "1" would ship 2'b11, a level the design never declared; a
    # multi-bit input left 'z' refuses with the pin named instead.
    _l20(tmp_path, {"test_mode": {"functional_values": {"mode": 1, "scan_enable": 0}},
                    "scan_chains": [{"scan_in": "scan_in"}]})
    vcd = tmp_path / "bus.vcd"
    vcd.write_text(VCD.replace('$var wire 1 $ p $end', '$var wire 2 % mode $end\n$var wire 1 $ p $end')
                   .replace('x$\n#10', 'bzz %\nx$\n#10'))
    ports = PORTS[:3] + [{"name": "mode", "direction": "input"}] + PORTS[3:]
    vec = tmp_path / "bus.vec.gz"
    head = ATE.write_pattern(vcd, "chip", ports, vec, undriven_levels=ATE.undriven_input_levels(tmp_path))
    shipped = ({r.split()[1].split("_")[3] for r in gzip.decompress(vec.read_bytes()).decode().splitlines()}
               if head["status"] == "WROTE" else set())
    assert "11" not in shipped, f"mode shipped as {shipped} for a declared functional value of 1"
    assert head["status"] == "REFUSED" and head["undriven_input"] == "mode"
    assert "multi-bit" in head["reason"]


def test_a_case_outside_the_step5_verdict_owes_no_pattern(tmp_path, monkeypatch):
    def row(name, disposition, blocking, state="no_oracle"):
        return {"name": name, "state": state, "reason": "no oracle",
                "step5_disposition": {"disposition": disposition, "blocking": blocking}}
    rows = [row("absent_option", "design_declared_na", False), row("ruled_out", "excluded_by_ruling", False),
            row("open_case", "not_measured", True), row("credited", "isa_credited", False),
            row("still_blocking", "design_declared_na", True), row("failed_case", "design_declared_na", False, "failed")]
    monkeypatch.setattr(ATE, "load_step5", lambda project: {"cases": rows})
    record = tmp_path / ATE.STEP5_RECORD_REL
    record.parent.mkdir(parents=True)
    record.write_text("{}")
    out = ATE.emit(tmp_path, tmp_path / "patterns", [r["name"] for r in rows])
    assert [r["case"] for r in out["excluded"]] == ["absent_option", "ruled_out"]
    assert [r["case"] for r in out["not_converted"]] == ["open_case", "credited", "still_blocking", "failed_case"]
