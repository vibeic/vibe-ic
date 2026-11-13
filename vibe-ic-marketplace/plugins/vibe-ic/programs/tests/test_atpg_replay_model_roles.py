import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.steps import StepError, StepException

import atpg_pattern_replay as replay
from test_atpg_pattern_replay import _fixture, _native_loc_report, _run


def _chain_roles(monkeypatch, roles):
    monkeypatch.setattr(replay, "_native_chain", lambda *args: SimpleNamespace(
        cells=("f0", "f1"), supplies={}, power_only_ports=roles))


def _append_model(state, config, instance, model):
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", instance + "\nendmodule"))
    path = Path(config["CELL_VERILOG_MODELS"][0])
    path.write_text(path.read_text() + model)


def test_unobserved_empty_functional_branch_is_not_a_measured_replay(tmp_path, monkeypatch):
    state, config, vectors = _fixture(tmp_path, monkeypatch)
    original_vectors = vectors.read_bytes()
    document = json.loads(original_vectors)
    assert [row["vector"][3][1] for row in document["coverageList"]] == [2, 1, 3]
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("assign result=", '''wire missing_value;
functional_logic unobserved(.Y(missing_value));
assign result=(data==2'b00) ? {missing_value,missing_value} : '''))
    path = Path(config["CELL_VERILOG_MODELS"][0])
    path.write_text(path.read_text() + "module functional_logic(output Y); endmodule\n")
    _chain_roles(monkeypatch, {})
    directory = tmp_path / "patterns"
    try:
        manifest = replay.prepare_stuck_at_replay(tmp_path, directory, state=state, config=config)
    except StepException as exc:
        assert "NOT_MEASURED" in str(exc) and "functional_logic" in str(exc)
        assert not (directory / "pattern_replay.json").exists()
    else:
        metrics = _run(manifest, state, tmp_path / "simulate")
        assert metrics["vibeic__pattern_replay__vector__count"] == 3
        assert metrics["final_pattern_good_machine_errors"] == 0
        assert vectors.read_bytes() == original_vectors
        pytest.fail("Empty functional_logic was accepted despite all three vectors avoiding its reachable branch")
    assert vectors.read_bytes() == original_vectors


@pytest.mark.parametrize("model,instance,roles", [
    ("module functional_logic(inout Y); endmodule\n",
     "wire signal_wire;\nfunctional_logic unknown(.Y(signal_wire));", {}),
    ("module functional_logic(inout RAIL,output Y); endmodule\n",
     "wire rail,signal_wire;\nfunctional_logic unknown(.RAIL(rail),.Y(signal_wire));", {}),
    ("module functional_logic(inout RAIL); endmodule\n",
     "wire rail;\nfunctional_logic unknown(.RAIL(rail));",
     {"another_master": frozenset({"RAIL"})}),
    ("module functional_logic(inout RAIL,output EXTRA); endmodule\n",
     "wire rail,extra;\nfunctional_logic unknown(.RAIL(rail),.EXTRA(extra));",
     {"functional_logic": frozenset({"RAIL"})}),
    ("module functional_logic(inout TERMINAL); endmodule\n",
     "wire rail;\nfunctional_logic unknown(.TERMINAL(rail));",
     {"functional_logic": frozenset({"RAIL"})}),
    ("module functional_logic(output Y); supply1 unrelated; endmodule\n",
     "wire signal_wire;\nfunctional_logic unknown(.Y(signal_wire));", {}),
    ("module functional_logic(inout RAIL); endmodule\n",
     "wire rail;\nfunctional_logic unknown(.RAIL(rail));",
     {"functional_logic": frozenset()}),
    ("module functional_logic; endmodule\n", "functional_logic unknown();",
     {"functional_logic": frozenset()}),
    ('''module functional_logic(RAIL
`ifdef FUNCTIONAL
, EXTRA
`endif
);
inout RAIL;
`ifdef FUNCTIONAL
output EXTRA;
`endif
endmodule
''', "wire rail;\nfunctional_logic unknown(.RAIL(rail));",
     {"functional_logic": frozenset({"RAIL"})}),
    ("module functional_logic(inout RAIL, (* keep = 1 *) output EXTRA); endmodule\n",
     "wire rail,extra;\nfunctional_logic unknown(.RAIL(rail),.EXTRA(extra));",
     {"functional_logic": frozenset({"RAIL"})}),
    ("module functional_logic(inout [1:0] RAIL); endmodule\n",
     "wire [1:0] rail;\nfunctional_logic unknown(.RAIL(rail));",
     {"functional_logic": frozenset({"RAIL"})}),
], ids=["inout_signal", "mixed_signal_pg", "unknown_master", "extra_model_port",
        "mismatched_model_port", "unused_supply", "zero_mterms", "zero_model_ports",
        "conditional_model_port", "attributed_extra_model_port", "wide_model_pg_port"])
def test_blackbox_without_complete_native_pg_authority_stays_unmeasured(
        tmp_path, monkeypatch, model, instance, roles):
    state, config, vectors = _fixture(tmp_path, monkeypatch)
    original_vectors = vectors.read_bytes()
    _append_model(state, config, instance, model)
    _chain_roles(monkeypatch, roles)
    with pytest.raises(StepException, match="NOT_MEASURED.*functional_logic"):
        replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    assert not (tmp_path / "patterns/pattern_replay.json").exists()
    assert vectors.read_bytes() == original_vectors


def test_explicit_generic_pg_roles_keep_the_actual_supply_models_and_native_replay(
        tmp_path, monkeypatch):
    state, config, report = _native_loc_report(tmp_path, monkeypatch)
    samples = {entry["path"]: (tmp_path / entry["path"]).read_bytes()
               for entry in report["native_two_pattern_models"]["models"]}
    _append_model(state, config, '''wire p,g;
rail_bridge bridge(.P(p),.G(g));
high_source high(.P(p));
low_source low(.G(g));
initial begin
  #1;
  if(p!==1'b1 || g!==1'b0) $fatal(1,"native supply models lost their drive");
end''', '''module rail_bridge(inout P,G);
endmodule
module high_source(P);
inout P;
supply1 P;
endmodule
module low_source(G);
inout G;
supply0 G;
endmodule
''')
    _chain_roles(monkeypatch, {"rail_bridge": frozenset({"P", "G"}),
                              "high_source": frozenset({"P"}),
                              "low_source": frozenset({"G"})})
    manifest = replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
        config=config, report=report, model_name="transition")
    metrics = _run(manifest, state, tmp_path / "simulate")
    assert metrics["final_pattern_good_machine_errors"] == 0
    assert metrics["vibeic__pattern_replay__vector__count"] == 2
    assert all((tmp_path / path).read_bytes() == original for path, original in samples.items())


def test_complete_but_wrong_functional_model_remains_a_native_mismatch_failure(
        tmp_path, monkeypatch):
    state, config, report = _native_loc_report(tmp_path, monkeypatch)
    samples = {entry["path"]: (tmp_path / entry["path"]).read_bytes()
               for entry in report["native_two_pattern_models"]["models"]}
    model = Path(config["CELL_VERILOG_MODELS"][0])
    original = model.read_text()
    assert "Q <= SE ? SI : D;" in original
    model.write_text(original.replace("Q <= SE ? SI : D;", "Q <= SE ? SI : ~D;"))
    _chain_roles(monkeypatch, {})
    manifest = replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
        config=config, report=report, model_name="transition")
    directory = tmp_path / "simulate"
    with pytest.raises(StepError, match="pattern replay verdict FAIL"):
        _run(manifest, state, directory)
    result = json.loads((directory / "pattern_replay_results.json").read_text())
    assert result["verdict"] == "FAIL"
    assert result["runs"][0]["compile_rc"] == 0
    assert result["runs"][0]["sim_rc"] != 0
    assert result["runs"][0]["good_machine_errors"] > 0
    assert all((tmp_path / path).read_bytes() == original for path, original in samples.items())
