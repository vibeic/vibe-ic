"""Netlist equivalence of a design with two independent clock inputs.

Modelling every clock edge with clk2fflogic renames each register differently on the two
sides, so EQY loses its match points and proves the whole design in one partition. The
registers must stay match points, a register whose name synthesis lost must find its
partner, and a wrong clock, reset value or data function must still fail.
"""
import json
import shutil
import subprocess

import pytest

import eqy_register_points
from eqy_register_points import clock_step_map, register_points
from flow_native_adapters import Commands
from flow_native_verification import eqy

RTL = """module unit(input clk_a, clk_b, rst_a_n, rst_b_n, input [7:0] data, input [1:0] go, output [7:0] a_out, b_out,
            output [1:0] big);
  reg [7:0] taken, meta, sync;
  always @(posedge clk_a or negedge rst_a_n) if (!rst_a_n) taken <= 8'h5a; else if (go[0]) taken <= data + taken;
  always @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) {meta, sync} <= 0; else {meta, sync} <= {taken, meta};
  assign a_out = taken;
  assign b_out = sync ^ {8{sync[3]}};
  for (genvar i = 0; i < 2; i = i + 1) begin : lane
    // Recoded by synthesis, and its raw code is data as well.
    reg [3:0] rounds, count;
    always @(posedge clk_a or negedge rst_a_n) if (!rst_a_n) rounds <= 0; else case (rounds)
      4'b0000: rounds <= go[i] ? 4'b1100 : 4'b1010;
      4'b1100: if (go[0]) rounds <= 4'b1010;
      4'b1010: rounds <= 4'b1110;
      4'b1110: rounds <= 4'b1100;
      default: rounds <= 4'b0000;
    endcase
    always @(posedge clk_a or negedge rst_a_n) if (!rst_a_n) count <= 0; else count <= count + 1'b1;
    assign big[i] = count >= rounds - 1'b1;
  end
endmodule
"""
CHANGES = {
    "none": None,
    "other_clock": ("always @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) {meta, sync} <= 0; else {meta, sync} <= {taken, meta};",
                    "always @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) meta <= 0; else meta <= taken;\n"
                    "always @(posedge clk_a or negedge rst_b_n) if (!rst_b_n) sync <= 0; else sync <= meta;"),
    "other_edge": ("always @(posedge clk_b", "always @(negedge clk_b"),
    "other_reset": ("always @(posedge clk_b or negedge rst_b_n) if (!rst_b_n)", "always @(posedge clk_b or negedge rst_a_n) if (!rst_a_n)"),
    "reset_value": ("8'h5a", "8'h5b"),
    "data": ("data + taken", "data - taken"),
    "state_code": ("4'b1010: rounds <= 4'b1110", "4'b1010: rounds <= 4'b0000"),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_two_clock_design_is_compared_register_by_register(tmp_path, change):
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    gold, source, gate, cells = [tmp_path / name for name in ("unit.v", "mapped.v", "unit.nl.v", "cells.lib")]
    gold.write_text(RTL)
    source.write_text(RTL.replace(*CHANGES[change]) if CHANGES[change] else RTL)
    assert change == "none" or source.read_text() != RTL
    cells.write_text("library(neutral) {}\n")
    subprocess.run(["yosys", "-p", f"read_verilog -sv {source}; synth -top unit -flatten -encfile {tmp_path / 'fsm_encoding.enc'}; "
                    f"splitnets; write_verilog -noattr -noexpr {gate}"], check=True, capture_output=True)
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(cells)]}})
    step = result["native_steps"][0]
    if change == "none":
        assert step["status"] == "PASS" and step["clock_model"] == "independent_clocks", result
        largest = max(len(line.partition(":")[2].split())
                      for line in (directory / "scratch/partition.list").read_text().splitlines())
        assert largest <= 8, result["detail"]
    else:
        assert step["status"] == "FAIL", result


def _design(cells, ports, names):
    return {"modules": {"unit": {"ports": ports, "cells": cells, "netnames": names}}}


def _write(tmp_path, side, clock_reader=False, latch=False):
    """One flip-flop of each of two clocks after clock_step_map, written as Yosys writes it."""
    cell = lambda kind, attributes=None, **pins: {"type": kind, "parameters": {}, "attributes": attributes or {},
                                                   "connections": {pin: [bit] for pin, bit in pins.items()}}
    cells, names = {}, {}
    for number, clock in enumerate((2, 3)):
        base = 10 + 10 * number
        cells.update({f"enable{number}": cell("$_MUX_", {"vibeic_edge": "P"}, A=base, B=4, S=clock, Y=base + 1),
                      f"state{number}": cell("$_FF_", D=base + 1, Q=base)})
        names[f"vibeic_{side}_{number}"] = {"bits": [base]}
        names[f"r{number}" if side == "gold" else f"_{number}_"] = {"bits": [base]}
    if clock_reader:
        cells["reader"] = cell("$_AND_", A=2, B=4, Y=40)
    if latch:
        cells["latch"] = cell("$_DLATCH_P_", E=2, D=4, Q=41)
    ports = {name: {"direction": "input", "bits": [bit]} for name, bit in (("clk_a", 2), ("clk_b", 3), ("d", 4))}
    path = tmp_path / f"{side}.json"
    path.write_text(json.dumps(_design(cells, ports, names)))
    return path


def test_a_register_without_its_name_is_paired_by_clock_and_next_state(tmp_path):
    points, detail = register_points(_write(tmp_path, "gold"), _write(tmp_path, "gate"), "unit")
    renamed = [dict(line.split()[1:][::-1] for line in points[side] if line.count(" ") == 2 and " vibeic" in line)
               for side in ("gold", "gate")]
    assert renamed == [{"r0": "vibeic_gold_0", "r1": "vibeic_gold_1"}, {"r0": "vibeic_gate_0", "r1": "vibeic_gate_1"}]
    assert "2 registers matched, 0 by name and 2 by equal simulated next state" in detail


@pytest.mark.parametrize("fault", ["clock_reader", "latch"])
def test_the_model_is_not_used_where_a_clock_is_data_or_a_latch_is_left(tmp_path, fault):
    points, _ = register_points(_write(tmp_path, "gold", **{fault: True}), _write(tmp_path, "gate"), "unit")
    assert points is None


def test_the_step_model_has_no_clock_pin():
    text = clock_step_map()
    assert text.count("module \\$_DFF_") == 10
    assert ".C(" not in text and "\\$_FF_ state" in text
    assert eqy_register_points.__doc__


def test_reset_does_not_imply_power_up():
    assert "(* init" not in clock_step_map()


def test_opposite_initial_values_before_reset_are_observable(tmp_path):
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    rtl = """module unit(input a, b, rst_n, d, output reg x, y);
      initial x = 0;
      always @(posedge a or negedge rst_n) if (!rst_n) x <= 0; else x <= d;
      always @(posedge b or negedge rst_n) if (!rst_n) y <= 0; else y <= x;
    endmodule
    """
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text(rtl)
    gate.write_text(rtl.replace("initial x = 0", "initial x = 1"))
    cells.write_text("library(neutral) {}\n")
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(cells)]}})
    step = result["native_steps"][0]
    assert step["clock_model"] == "clk2fflogic" and step["status"] == "FAIL", result


def test_unreadable_recoding_keeps_native_clock_lowering(tmp_path):
    from flow_native_verification import eqy_register_source

    encoding = tmp_path / "fsm_encoding.enc"
    encoding.write_text(".fsm unit\n")
    script, _, _ = eqy_register_source(tmp_path, "async2sync\n", "unit", encoding, None)
    assert script is None


@pytest.mark.parametrize("gold_words", [
    ["unit lane[0].state"], ["other lane[0].state"], ["unit lane[1].state"],
    ["unit lane[0].state", "unit lane[0].state"],
    ["unit lane[0].state", "unit extra.state"], ["unit prefix.lane[0].state"],
])
def test_indexed_encoding_identity(tmp_path, gold_words):
    from flow_native_verification import eqy_register_source

    def report(words):
        return "".join(f".fsm {word}\n.map 00 01\n.map 01 10\n" for word in words)

    encoding = tmp_path / "fsm_encoding.enc"
    expected = ["unit lane[0].state"]
    encoding.write_text(report(expected))

    class Probe:
        def run(self, argv):
            side = argv[-1].stem.removeprefix("register_probe_")
            _write(tmp_path, side).rename(argv[-1].with_suffix(".json"))
            if side == "gold":
                assert "fsm_recode -encfile gold_fsm_encoding.enc" in argv[-1].read_text().splitlines()
                (tmp_path / "gold_fsm_encoding.enc").write_text(report(gold_words))
            return subprocess.CompletedProcess(argv, 0)

    source = "[script]\n[gold]\nrename -hide a:fsm_encoding=auto\n[script]\nasync2sync\n"
    script, _, _ = eqy_register_source(tmp_path, source, "unit", encoding, Probe())
    assert (script is not None) == (gold_words == expected)


def test_indexed_encoding_identity_selection(tmp_path):
    from librelane_eqy import eqy_script

    report = tmp_path / "fsm_encoding.enc"
    report.write_text(".fsm unit lane[0].state\n.map 00 01\n")
    script = eqy_script("unit", [], tmp_path / "unit.nl.v", "cells.lib", synthesis={})
    assert "setattr -unset fsm_encoding w:* unit/w:lane[[]0].state %d\n" in script
    assert script.index("\nflatten\n") < script.index("\nfsm_detect\n")


@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("active_value", [0, 1])
def test_reset_assertion_and_capture(tmp_path, monkeypatch, native, active_value):
    """Both models sample D before the edge. Resetting x to zero makes r ? 0 : x equal x."""
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    if native:
        monkeypatch.setattr("flow_native_verification.eqy_register_source", lambda *args: (None, "", []))
    rtl = """module unit(input a, b, r, d, output reg x, y);
      always @(posedge a or posedge r) if (r) x <= 0; else x <= d;
      always @(posedge b) y <= x;
    endmodule
    """
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text(rtl)
    gate.write_text(rtl.replace("y <= x", f"y <= r ? 1'b{active_value} : x"))
    cells.write_text("library(neutral) {}\n")
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(cells)]}})
    step = result["native_steps"][0]
    assert step["clock_model"] == ("clk2fflogic" if native else "independent_clocks"), result
    assert step["status"] == ("FAIL" if active_value else "PASS"), result


@pytest.mark.parametrize("module", ["unit", "other"])
def test_indexed_encoding_identity_requires_scoped_replay(tmp_path, module):
    from flow_native_verification import eqy_register_source

    report = tmp_path / "fsm_encoding.enc"
    report.write_text(f".fsm {module} lane[0].state\n.map 00 01\n")
    source = ("rename -hide a:fsm_encoding=auto\n" if module == "other" else "") + "async2sync\n"
    assert eqy_register_source(tmp_path, source, "unit", report, None)[0] is None


def test_ascending_register_and_input_indices_follow_yosys_lsb_order(tmp_path):
    gold_file, gate_file = (_write(tmp_path, side) for side in ("gold", "gate"))
    for path, side in ((gold_file, "gold"), (gate_file, "gate")):
        data = json.loads(path.read_text())
        module = data["modules"]["unit"]
        names = module["netnames"]
        # The two registers share a clock. A reversed name match would thus
        # be admissible by domain yet prove the wrong state obligations.
        module["cells"]["enable1"]["connections"]["S"] = [2]
        module["cells"]["enable1"]["connections"]["B"] = [5]
        del module["ports"]["d"]
        module["ports"]["data"] = {"direction": "input", "bits": [4, 5], "offset": 3, "upto": 1}
        if side == "gold":
            del names["r0"], names["r1"]
            names["r"] = {"bits": [10, 20], "offset": 3, "upto": 1}
        else:
            del names["_0_"], names["_1_"]
            names["r[4]"] = {"bits": [10]}
            names["r[3]"] = {"bits": [20]}
        path.write_text(json.dumps(data))
    gold = eqy_register_points._Side(gold_file, "unit", "gold")
    gate = eqy_register_points._Side(gate_file, "unit", "gate")
    assert gold.inputs[4] == gate.inputs[4] == "data[4]"
    assert gold.inputs[5] == gate.inputs[5] == "data[3]"
    assert gold.known == [{"r[4]"}, {"r[3]"}]
    assert eqy_register_points._by_name(gold, gate) == {0: 0, 1: 1}
    assert not eqy_register_points._disagreeing(gold, gate, {0: 0, 1: 1})
    # Alter only the candidate's second data input. Name matching must not
    # conceal the conflicting next-state function from the evidence/prover.
    data = json.loads(gate_file.read_text())
    data["modules"]["unit"]["cells"]["enable1"]["connections"]["B"] = [4]
    gate_file.write_text(json.dumps(data))
    changed = eqy_register_points._Side(gate_file, "unit", "gate")
    assert eqy_register_points._disagreeing(gold, changed, {0: 0, 1: 1}) == {1}


def test_fallback_register_names_avoid_ports_cells_and_existing_wires(tmp_path):
    files = {side: _write(tmp_path, side) for side in ("gold", "gate")}
    for side, path in files.items():
        data = json.loads(path.read_text())
        module = data["modules"]["unit"]
        names = module["netnames"]
        for n in (0, 1):
            del names[f"r{n}" if side == "gold" else f"_{n}_"]
        # Each kind of occupied name must be excluded on BOTH sides, even
        # where there is no real state relation to the collision.
        if side == "gold":
            module["ports"]["vibeic_register_0"] = {"direction": "output", "bits": ["0"]}
        else:
            names["vibeic_register_1"] = {"bits": [2]}
            module["cells"]["vibeic_register_2"] = module["cells"].pop("enable0")
        path.write_text(json.dumps(data))
    points, detail = register_points(files["gold"], files["gate"], "unit")
    assert points is not None, detail
    for side in files:
        chosen = [line.split()[-1] for line in points[side] if line.startswith(f"rename vibeic_{side}_")]
        assert chosen == ["vibeic_register_3", "vibeic_register_4"]


@pytest.mark.parametrize("wrong_data", [False, True])
def test_native_ascending_register_to_scalarized_netlist(tmp_path, wrong_data):
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    rtl = """module unit(input a, b, input [3:4] d, output [3:4] o, output reg extra);
      reg [3:4] r;
      always @(posedge a) r <= d;
      always @(posedge b) extra <= r[3];
      assign o = r;
    endmodule
    """
    gold, src, gate, cells = [tmp_path / name for name in ("gold.v", "source.v", "gate.v", "cells.lib")]
    gold.write_text(rtl)
    src.write_text(rtl.replace("r <= d", "r <= {d[3], ~d[4]}") if wrong_data else rtl)
    cells.write_text("library(neutral) {}\n")
    subprocess.run(["yosys", "-p", f"read_verilog -sv {src}; synth -top unit -flatten; "
                    f"splitnets; write_verilog -noattr -noexpr {gate}"], check=True, capture_output=True)
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(cells)]}})
    step = result["native_steps"][0]
    assert step["clock_model"] == "independent_clocks", result
    assert step["status"] == ("FAIL" if wrong_data else "PASS"), result


def test_native_fallback_register_name_cannot_collide_with_port(tmp_path):
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    rtl = """module unit(input a, b, d, output reg vibeic_register_0, out);
      always @(posedge a) vibeic_register_0 <= d;
      always @(posedge b) out <= vibeic_register_0;
    endmodule
    """
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text(rtl)
    gate.write_text(rtl)
    cells.write_text("library(neutral) {}\n")
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                         "LIB": {"typical": [str(cells)]}})
    step = result["native_steps"][0]
    assert step["clock_model"] == "independent_clocks" and step["status"] == "PASS", result
    script = (directory / "equivalence.eqy").read_text()
    aliases = [line.split()[-1] for line in script.splitlines()
               if line.startswith(("rename vibeic_gold_", "rename vibeic_gate_")) and len(line.split()) == 3]
    assert any(name.startswith("vibeic_register_") for name in aliases), script
    assert "vibeic_register_0" not in aliases


@pytest.mark.parametrize("collision", ["cell", "marked", "point"])
def test_normal_register_alias_respects_live_cell_and_marked_names(tmp_path, collision):
    gold, gate = (_write(tmp_path, side) for side in ("gold", "gate"))
    g = json.loads(gold.read_text())
    h = json.loads(gate.read_text())
    gm, hm = g["modules"]["unit"], h["modules"]["unit"]
    if collision == "cell":
        hm["cells"]["r0"] = hm["cells"].pop("enable0")
        wanted = "r0"
    elif collision == "marked":
        hm["netnames"]["r0"] = {"bits": [80], "hide_name": 1,
                                 "attributes": {"vibeic_register": 1}}
        wanted = "r0"
    else:
        # Opposite-side point still exists until its own later rename.
        gm["netnames"]["vibeic_gate_1"] = gm["netnames"].pop("r0")
        wanted = "vibeic_gate_1"
    gold.write_text(json.dumps(g))
    gate.write_text(json.dumps(h))
    points, detail = register_points(gold, gate, "unit")
    assert points is not None, detail
    for side in ("gold", "gate"):
        aliases = [line.split()[-1] for line in points[side] if line.startswith(f"rename vibeic_{side}_")]
        assert wanted not in aliases
        assert aliases[0].startswith("vibeic_register_")
        assert aliases[1] == "r1"  # normal, safely hidden wire alias still usable
@pytest.mark.parametrize("kind", ["inverted", "scope", "connected_scope", "derived"])
def test_independent_clock_reset_structure(tmp_path, kind):
    path = _write(tmp_path, "gate")
    data = json.loads(path.read_text())
    module = data["modules"]["unit"]
    cells = module["cells"]
    if "scope" in kind:
        cells["scope"] = {"type": "$scopeinfo", "attributes": {},
                          "connections": {} if kind == "scope" else {"A": [4]}}
    else:
        module["ports"]["rst_n"] = {"direction": "input", "bits": [50]}
        cells["inv"] = {"type": "$_NOT_", "attributes": {},
                        "connections": {"A": [50 if kind == "inverted" else 20], "Y": [51]}}
        cells["clear"] = {"type": "$_MUX_", "attributes": {"vibeic_reset": "P0"},
                          "connections": {"A": [11], "B": ["0"], "S": [51], "Y": [52]}}
        cells["state0"]["connections"]["D"] = [52]
    path.write_text(json.dumps(data))
    side = eqy_register_points._Side(path, "unit", "gate")
    if kind in ("connected_scope", "derived"):
        assert side.independent_clocks() is None
        return
    assert side.independent_clocks() == {"clk_a[0]": {"P"}, "clk_b[0]": {"P"}}
    if kind == "inverted":
        assert side.domain(side.flops[0]) == ("clk_a[0]", "P", "rst_n[0]", "N")
        inputs = {"clk_a[0]": 1, "clk_b[0]": 0, "rst_n[0]": 0, "d[0]": 1}
        assert side.next_state([1, 0], inputs, 1)[0] == 0
        inputs["rst_n[0]"] = 1
        assert side.next_state([1, 0], inputs, 1)[0] == 1


@pytest.mark.parametrize("wrong_polarity", [False, True])
def test_native_inverted_primary_reset_preserves_equivalence(tmp_path, wrong_polarity):
    """A physical inverter in an async-reset path must remain in native EQY."""
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("""module unit(input a,b,rst_n,d, output reg x,y);
      always @(posedge a or negedge rst_n) if (!rst_n) x<=0; else x<=d;
      always @(posedge b) y<=x;
      endmodule
    """)
    gate_rtl = r"""module unit(input a,b,rst_n,d, output x,y);
      (* keep *) wire r;
      \$_NOT_ inv (.A(rst_n),.Y(r));
      \$_DFF_PP0_ xff (.C(a),.D(d),.R(r),.Q(x));
      \$_DFF_P_ yff (.C(b),.D(x),.Q(y));
      endmodule
    """
    gate.write_text(gate_rtl.replace(".R(r)", ".R(rst_n)") if wrong_polarity else gate_rtl)
    cells.write_text("library(neutral) {}\n")
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config={"DESIGN_NAME":"unit", "VERILOG_FILES":[str(gold)], "DEFAULT_CORNER":"typical",
                         "LIB":{"typical":[str(cells)]}})
    step = result["native_steps"][0]
    assert step["status"] == ("FAIL" if wrong_polarity else "PASS"), result
    assert step["clock_model"] == "independent_clocks", result
