"""A pad ring whose IO enables are tied to the IO supply records, and simulates,
the supply order the foundry relies on (core supply before IO supply)."""
import json
import re

import pytest

import flow_native_verification as verify
import pad_ring_power_up as power_up
from flow_native_adapters import Commands

_RAILS = {"VCCD": "VPWR", "VCCHIB": "VPWR", "VDDA": "VDDIO", "VDDIO": "VDDIO", "VDDIO_Q": "VDDIO_Q",
          "VSSA": "VSSIO", "VSSD": "VGND", "VSSIO": "VSSIO", "VSSIO_Q": "VSSIO_Q", "VSWITCH": "VDDIO"}


def _supply(port, fed, master):
    return {"port": port, "master": master, "is_supply_pad": True, "terminal": port,
            "supply_connections": {**_RAILS, port: port}, "derivation": {"bond": port, "fed_rail": fed}}


def _ring(enable_tied=True):
    """The shape of the SHA256 IC preparation record (77 gpiov2 pads, one supply quad)."""
    ties = {"ENABLE_H": 1, "HLD_H_N": 1, "ENABLE_VDDIO": 1, "ENABLE_INP_H": 0, "ENABLE_VDDA_H": 0}
    local = {"ENABLE_H": "TIE_HI_ESD", "HLD_H_N": "TIE_HI_ESD", "ENABLE_INP_H": "TIE_LO_ESD",
             "ENABLE_VDDA_H": "TIE_LO_ESD"}
    if not enable_tied:
        ties.pop("ENABLE_H")
        local.pop("ENABLE_H")
    return {"u_pad_signal_5": {"port": "address[2]", "master": "sky130_ef_io__gpiov2_pad",
                               "power_connections": dict(_RAILS), "ties": ties, "local_tie_sources": local},
            "u_pad_supply_0": _supply("VCCD_PAD", "VCCD", "sky130_ef_io__vccd_lvc_clamped_pad"),
            "u_pad_supply_1": _supply("VSSD_PAD", "VSSD", "sky130_ef_io__vssd_lvc_clamped_pad"),
            "u_pad_supply_2": _supply("VDDIO_PAD", "VDDIO", "sky130_ef_io__vddio_hvc_clamped_pad"),
            "u_pad_supply_3": _supply("VSSIO_PAD", "VSSIO", "sky130_ef_io__vssio_hvc_clamped_pad"),
            "u_pad_supply_4": {"port": "connector", "is_ring_connector": True, "is_supply_pad": False,
                               "supply_connections": {"VCCD": "VPWR"}}}


def _preparation(pads):
    return {"pads": pads, "pad_sides": {"N": list(pads), "S": [], "E": [], "W": []}}


def test_supply_tied_enable_records_core_before_io_with_its_ports():
    record = power_up.sequence(_ring())
    assert record["pads"] == ["u_pad_signal_5"]
    assert record["core_supply_ports"] == ["VCCD_PAD"]
    assert record["io_supply_ports"] == ["VDDIO_PAD"]
    assert record["ground_ports"] == ["VSSD_PAD", "VSSIO_PAD"]
    assert record["unclassified_supply_ports"] == []
    assert record["requirement"].startswith("The core supply")
    assert record["convention"] == "flow/rtl_conventions.json#pad_ring_supply_tied_enable_power_up"
    assert any(":423" in source["statement"] for source in record["sources"])
    assert "sky130_fd_io.v:4876" in " ".join(record["model_check"]["locations"])


def test_an_enable_driven_by_a_signal_needs_no_supply_order():
    assert power_up.sequence(_ring(enable_tied=False)) is None


def test_the_convention_keeps_enable_vdda_h_low_and_changes_no_limit():
    entry = power_up.convention()
    assert "ENABLE_VDDA_H stays tied low" in entry["enable_vdda_h"]
    assert "metric_bound" not in entry


def test_gls_plan_refuses_a_supply_port_it_cannot_class(tmp_path):
    pads = _ring()
    pads["u_pad_supply_5"] = _supply("VDDA_PAD", "VDDA_OTHER", "some_pad")
    chip = tmp_path / "work/flow/chip"
    chip.mkdir(parents=True)
    (chip / "preparation.json").write_text(json.dumps(_preparation(pads)))
    plan = power_up.gls_plan(tmp_path)
    assert plan["unclassified_supply_ports"] == ["VDDA_PAD"] and "VDDA_PAD" in plan["refused"]


def _prepared_and_powered_ring(tmp_path):
    pads = _ring()
    chip = tmp_path / "work/flow/chip"
    chip.mkdir(parents=True)
    path = chip / "preparation.json"
    path.write_text(json.dumps(_preparation(pads)))
    instances = []
    for name, pad in pads.items():
        if "master" not in pad:
            continue
        pins = dict(pad.get("power_connections") or pad["supply_connections"])
        if "ties" in pad:
            pins.update(ENABLE_H="tie", TIE_HI_ESD="tie")
        wiring = ", ".join(f".{pin}({net})" for pin, net in pins.items())
        instances.append(f"{pad['master']} {name} ({wiring});")
    return path, "module chip();\n" + "\n".join(instances) + "\nendmodule\n"


def test_missing_or_stale_preparation_cannot_drop_the_native_supply_ties(tmp_path):
    _, native = _prepared_and_powered_ring(tmp_path)
    plan = power_up.gls_plan(tmp_path)
    power_up.validate_wiring(plan, native)
    with pytest.raises(ValueError, match="missing"):
        power_up.validate_wiring(None, native)
    with pytest.raises(ValueError, match="extra"):
        power_up.validate_wiring(plan, native.replace("u_pad_signal_5", "another_pad"))
    with pytest.raises(ValueError, match="extra"):
        power_up.validate_wiring(plan, native.replace(".ENABLE_H(tie)", ".ENABLE_H(reset)"))


@pytest.mark.parametrize("damage", ["foreign rail", "missing pin", "foreign bond", "NaN rail"])
def test_same_pad_names_cannot_reuse_foreign_supply_wiring(tmp_path, damage):
    path, native = _prepared_and_powered_ring(tmp_path)
    preparation = json.loads(path.read_text())
    pads = preparation["pads"]
    if damage == "foreign rail":
        pads["u_pad_supply_0"]["supply_connections"]["VDDIO_Q"] = "stale_vddio_q"
    elif damage == "missing pin":
        del pads["u_pad_signal_5"]["power_connections"]["VCCHIB"]
    elif damage == "foreign bond":
        pads["u_pad_supply_0"]["supply_connections"]["VCCD_PAD"] = "foreign_port"
    else:
        pads["u_pad_signal_5"]["power_connections"]["VCCHIB"] = float("nan")
    path.write_text(json.dumps(preparation))
    plan = power_up.gls_plan(tmp_path)
    if damage == "foreign bond":
        assert "cannot class" in plan["refused"]
        return
    with pytest.raises(ValueError, match="supply wiring"):
        power_up.validate_wiring(plan, native)


def test_duplicate_preparation_field_cannot_replace_the_current_pad_map(tmp_path):
    path, _ = _prepared_and_powered_ring(tmp_path)
    path.write_text(path.read_text()[:-1] + ', "pads": {}}')
    with pytest.raises(ValueError, match="repeats field pads"):
        power_up.gls_plan(tmp_path)


@pytest.mark.parametrize("port", [None, "", float("nan"), "foreign_port", "VCCD_PAD"])
def test_bonded_supply_cannot_drive_a_port_other_than_its_native_bond(tmp_path, port):
    path, native = _prepared_and_powered_ring(tmp_path)
    power_up.validate_wiring(power_up.gls_plan(tmp_path), native)
    preparation = json.loads(path.read_text())
    supply_pad = preparation["pads"]["u_pad_supply_3"]
    if port is None:
        del supply_pad["port"]
    else:
        supply_pad["port"] = port
    path.write_text(json.dumps(preparation))
    assert "cannot class" in power_up.gls_plan(tmp_path)["refused"]


@pytest.mark.parametrize("damage", ["missing", "empty", "NaN", "duplicate", "foreign", "missing bond"])
def test_power_up_needs_all_placed_pad_records(tmp_path, damage):
    path, _ = _prepared_and_powered_ring(tmp_path)
    preparation = json.loads(path.read_text())
    side = preparation["pad_sides"]["N"]
    if damage == "missing":
        del preparation["pad_sides"]
    elif damage == "empty":
        side.clear()
    elif damage == "NaN":
        side[0] = float("nan")
    elif damage == "duplicate":
        side[0] = side[1]
    elif damage == "foreign":
        side[0] = "other_pad"
    else:
        del preparation["pads"]["u_pad_supply_3"]
    path.write_text(json.dumps(preparation))
    with pytest.raises(ValueError, match="placement list"):
        power_up.gls_plan(tmp_path)


_CHECKS = """specify
    specparam tsetup1 = 0;
    specparam thold = 5;
    $setuphold (posedge ENABLE_VDDIO, posedge ENABLE_H,     tsetup1, thold,  notifier_enable_h);
endspecify
"""


def test_hold_limit_is_the_models_own_specparam_with_its_location():
    hold, where = power_up.model_hold_ns({"fd_io.v": "module a;\n" + _CHECKS, "other.v": "module b;\n" + _CHECKS})
    assert hold == 5.0 and where == "fd_io.v:5, other.v:5"
    with pytest.raises(ValueError):
        power_up.model_hold_ns({"fd_io.v": _CHECKS, "b.v": _CHECKS.replace("thold = 5", "thold = 7")})
    with pytest.raises(ValueError):
        power_up.model_hold_ns({"cells.v": "module c; endmodule\n"})


@pytest.mark.parametrize("specparam", ["", "specparam thold = ;", "specparam thold = NaN;",
                                       "specparam thold = 5; specparam thold = 0;",
                                       "specparam thold = 0; specparam thold = 5;"])
def test_hold_limit_refuses_a_missing_or_damaged_specparam(specparam):
    damaged = _CHECKS.replace("specparam thold = 5;", specparam)
    with pytest.raises(ValueError, match="one numeric specparam"):
        power_up.model_hold_ns({"valid.v": _CHECKS, "damaged.v": damaged})


def test_hold_limit_ignores_comments_and_refuses_a_commented_out_check():
    with_comment = _CHECKS.replace("specparam thold = 5;",
                                   "specparam thold = 5; // specparam thold = 0;")
    assert power_up.model_hold_ns({"pad.v": with_comment}) == (5.0, "pad.v:4")
    with pytest.raises(ValueError, match="no single"):
        power_up.model_hold_ns({"pad.v": _CHECKS.replace("$setuphold", "// $setuphold")})


def test_hold_limit_refuses_a_prior_modules_specparam_and_a_truncated_block():
    previous = "module prior; specify specparam thold = 5; endspecify endmodule\n"
    missing = _CHECKS.replace("specparam thold = 5;", "")
    with pytest.raises(ValueError, match="one numeric specparam"):
        power_up.model_hold_ns({"pad.v": previous + "module current;\n" + missing + "endmodule\n"})
    truncated = _CHECKS.replace("endspecify", "")
    with pytest.raises(ValueError, match="outside a complete specify block"):
        power_up.model_hold_ns({"valid.v": _CHECKS, "truncated.v": truncated})


def test_io_supply_rises_after_the_hold_limit_and_the_reference_delay():
    sdf = ("(TIMESCALE 1ns)\n"
           "(INTERCONNECT u_pad_signal_5_3578.HI u_pad_signal_5.ENABLE_VDDIO (0.001:0.001:0.001) (0.002:0.002:0.002))\n"
           "(INTERCONNECT u_x.HI u_other.ENABLE_VDDIO (3.0:3.0:3.0) (3.0:3.0:3.0))\n"
           "(INTERCONNECT u_pad_signal_5.TIE_HI_ESD u_pad_signal_5.ENABLE_H (0.001:0.001:0.001))\n")
    assert power_up.io_rise_ns(5.0, sdf, ["u_pad_signal_5"]) == 6
    assert power_up.io_rise_ns(5.0, sdf.replace("1ns", "1ps"), ["u_pad_signal_5"]) == 6
    assert power_up.io_rise_ns(5.0, sdf.replace("0.002", "2000").replace("1ns", "1ps"),
                               ["u_pad_signal_5"]) == 7
    with pytest.raises(ValueError, match="lacks reference delays"):
        power_up.io_rise_ns(5.0, sdf, ["u_pad_signal_5", "u_pad_signal_6"])


@pytest.mark.parametrize("payload", ["", "(0.1", "()", "(NaN)", "(1e999)", "(0.1:0.2)", "(0.1:garbage:0.2)"])
def test_incomplete_or_invalid_reference_delay_cannot_supply_a_rise_time(payload):
    sdf = f"(TIMESCALE 1ns)\n(INTERCONNECT driver.HI pad.ENABLE_VDDIO {payload})"
    with pytest.raises(ValueError):
        power_up.io_rise_ns(5.0, sdf, ["pad"])


def test_stale_or_duplicate_reference_delay_cannot_supply_a_rise_time():
    edge = "(INTERCONNECT driver.HI pad.ENABLE_VDDIO (0.0:0.0:0.0))"
    with pytest.raises(ValueError, match="lacks reference delays"):
        power_up.io_rise_ns(5.0, "(TIMESCALE 1ns)\n" + edge, ["another_pad"])
    with pytest.raises(ValueError, match="ambiguous"):
        power_up.io_rise_ns(5.0, f"(TIMESCALE 1ns)\n{edge}\n{edge}", ["pad"])
    with pytest.raises(ValueError, match="TIMESCALE"):
        power_up.io_rise_ns(5.0, edge, ["pad"])
    sdf = '(TIMESCALE 1ns)\n(DESIGN "chip")\n' + edge
    with pytest.raises(ValueError, match="native top design"):
        power_up.io_rise_ns(5.0, sdf, ["pad"], design="other_chip")
    assert power_up.io_rise_ns(5.0, sdf, ["pad"], design="chip") == 5


def test_bench_drives_ground_and_core_from_zero_and_io_after_the_rise():
    plan = power_up.sequence(_ring())
    bench = ("`timescale 1ns/1ps\nmodule tb;\n reg clk = 0;\n"
             " sha256_chip dut (.clk(clk));\nendmodule\n")
    text, record = power_up.bind(bench, "sha256_chip", "dut", plan, 6)
    assert "wire flow_supply_VCCD_PAD = 1'b1;" in text
    assert "wire flow_supply_VSSIO_PAD = 1'b0;" in text
    assert ("reg flow_supply_VDDIO_PAD_drive = 1'b0;\nwire flow_supply_VDDIO_PAD = flow_supply_VDDIO_PAD_drive;\n"
            "integer flow_supply_VDDIO_PAD_rise_ns;\n") in text
    assert '$value$plusargs("FLOW_IO_RISE_NS=%d", flow_supply_VDDIO_PAD_rise_ns)' in text
    assert "#(flow_supply_VDDIO_PAD_rise_ns * 1ns) flow_supply_VDDIO_PAD_drive = 1'b1;" in text
    assert "$fatal" in text  # a missing rise time stops the run
    # The bench text does not depend on the rise time: one compile serves every corner.
    assert power_up.bind(bench, "sha256_chip", "dut", plan, 9)[0] == text
    assert power_up.plusarg(6) == "+FLOW_IO_RISE_NS=6"
    instance = re.search(r"sha256_chip dut \((.*?)\);", text, re.S)[1]
    assert ".VSSD_PAD(flow_supply_VSSD_PAD)" in instance and ".VDDIO_PAD(flow_supply_VDDIO_PAD)" in instance
    assert text.index("wire flow_supply_VCCD_PAD") < text.index("sha256_chip dut")
    assert record["io_supply_ports_1_from_ns"] == {"VDDIO_PAD": 6}
    with pytest.raises(ValueError):
        power_up.bind(bench, "sha256_chip", "other", plan, 6)


@pytest.mark.parametrize("port, value", [("VSSD_PAD", "1'b1"), ("VCCD_PAD", "1'b0"), ("VDDIO_PAD", "1'b1")])
def test_authored_conflicting_rails_cannot_claim_automatic_power_up(port, value):
    plan = power_up.sequence(_ring())
    bench = f"module tb;\n sha256_chip dut (.clk(clk), .{port}({value}));\nendmodule\n"
    with pytest.raises(ValueError, match="authored supply connections: " + port):
        power_up.bind(bench, "sha256_chip", "dut", plan, 6)


def test_gls_without_the_powered_netlist_is_not_measured_by_name(tmp_path, monkeypatch):
    project, run = tmp_path / "project", tmp_path / "run"
    (project / "work/flow/chip").mkdir(parents=True)
    run.mkdir()
    (project / "work/flow/chip/preparation.json").write_text(json.dumps(_preparation(_ring())))
    (project / "work/flow/chip/config.json").write_text(json.dumps({"DESIGN_NAME": "sha256_chip"}))
    bench, netlist, sdf = project / "tb.v", project / "chip.nl.v", project / "chip.sdf"
    bench.write_text("module tb; endmodule\n")
    netlist.write_text("module sha256_chip(); endmodule\n")
    sdf.write_text("(DELAYFILE)\n")
    monkeypatch.setattr(verify.shutil, "which", lambda name: "/bin/" + name)
    result = verify.gls(project, run, {"simulator": "icarus", "testbenches": [str(bench)]}, Commands(run),
                        state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
                        config={"DESIGN_NAME": "sha256_chip"})
    assert not result["ran"] and "powered netlist (State pnl)" in result["detail"], result


def test_citation_names_the_requirement_the_record_and_the_foundry_lines():
    from pad_ring_power_up import citation, convention
    entry = convention()
    text = citation({"requirement": entry["requirement"], "sources": entry["sources"],
                     "record": "work/flow/chip/preparation.json#power_up_sequence"})
    assert entry["requirement"] in text and "preparation.json#power_up_sequence" in text
    assert "user_guide.rst" in text and ":423-424" in text


def test_the_row_detail_keeps_the_power_up_phase_of_the_timing_arm(tmp_path, monkeypatch):
    # The workload combiner writes its own row detail; the timing arm's power-up
    # phase (and its pad count) must still be named in the row, failing or not.
    import flow_native_verification
    import gls_workload
    from flow_native_adapters import Commands

    bench = tmp_path / 'tb_all.py'
    bench.write_text('')
    phase = 'Power-up phase (flow/rtl_conventions.json#pad_ring_supply_tied_enable_power_up): powered netlist; '

    def native(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        timed = tool.get('simulator') != 'verilator'
        out = {'metrics': {'gls_failures': 3, 'power_up_supply_tied_enable_pads': 41} if timed else {'gls_failures': 0},
               'reports': [], 'tool_seconds': 0, 'exit_code': 1 if timed else 0,
               'native_steps': [{'name': 'GLS', 'ran': True, 'exit_code': 1 if timed else 0,
                                 'status': 'FAIL' if timed else 'PASS', 'corner': 'nom' if timed else None}]}
        if timed:
            out['power_up_detail'] = phase
        return out

    monkeypatch.setattr(flow_native_verification, 'gls', native)
    result = gls_workload.run(tmp_path, tmp_path, {'testbenches': [str(bench)]}, Commands(tmp_path),
                              state={'nl': 'n.v', 'sdf': {'nom': 's.sdf'}}, config={'DESIGN_NAME': 'top'})
    assert result['detail'].startswith(phase)
    assert result['metrics']['power_up_supply_tied_enable_pads'] == 41
    assert result['metrics']['gls_failures'] == 3


_CELL_MODELS = {
    "cells.v": """
`ifdef USE_POWER_PINS
module sky130_fd_sc_hd__fill_1 (VPWR, VGND, VPB, VNB);
  input VPWR; input VGND; input VPB; input VNB;
endmodule
module sky130_fd_sc_hd__diode_2 (DIODE, VPWR, VGND, VPB, VNB);
  input DIODE; input VPWR; input VGND; input VPB; input VNB;
endmodule
module sky130_fd_sc_hd__conb_1 (HI, LO, VPWR, VGND, VPB, VNB);
  output HI; output LO; input VPWR; input VGND; input VPB; input VNB;
  assign HI = 1'b1; assign LO = 1'b0;
endmodule
`else
module sky130_fd_sc_hd__fill_1 ();
  // Voltage supply signals
  supply1 VPWR; supply0 VGND; supply1 VPB ; supply0 VNB ;
endmodule
module sky130_fd_sc_hd__diode_2 (DIODE);
  input DIODE;
  supply1 VPWR; supply0 VGND; supply1 VPB; supply0 VNB;
endmodule
module sky130_fd_sc_hd__conb_1 (HI, LO);
  output HI; output LO;
  supply1 VPWR, VPB; supply0 VGND, VNB;
  assign HI = 1'b1; assign LO = 1'b0;
endmodule
`endif
""",
    "pads.v": """
module sky130_ef_io__connect_vcchib_vccd_and_vswitch_vddio_slice_20um(VCCHIB, VCCD, VSWITCH, VDDIO);
  inout VCCHIB; inout VCCD; inout VSWITCH; inout VDDIO;
  assign VCCHIB = VCCD;
endmodule
/* a signal pin named like a supply, never declared a supply by its model */
module odd_cell (VPWR);
  input VPWR;
endmodule
""",
}
_POWERED = """module chip (VPWR, VGND, a);
  inout VPWR; inout VGND; input a;
  wire t;
  sky130_fd_sc_hd__fill_1 FILLER_0 (.VPWR(VPWR), .VGND(VGND), .VPB(VPWR), .VNB(VGND));
  sky130_fd_sc_hd__fill_1 \\FILLER_1 (.VPWR(VPWR),
    .VGND(VGND), .VPB(VPWR), .VNB(VGND));
  sky130_fd_sc_hd__diode_2 ANTENNA_0 (.DIODE(a), .VPWR(VPWR), .VGND(VGND), .VPB(VPWR), .VNB(VGND));
  sky130_fd_sc_hd__conb_1 tie_0 (.HI(t), .LO(), .VPWR(VPWR), .VGND(VGND), .VPB(VPWR), .VNB(VGND));
  sky130_ef_io__connect_vcchib_vccd_and_vswitch_vddio_slice_20um slice_0 (.VCCHIB(VPWR), .VCCD(VPWR), .VSWITCH(VPWR), .VDDIO(VPWR));
  odd_cell odd_0 (.VPWR(t));
endmodule
"""


def test_simulation_netlist_leaves_out_only_cells_whose_model_has_only_supply_ports():
    from sdf_gate_sim import _instances
    text, dropped = power_up.simulation_netlist(_POWERED, _CELL_MODELS)
    assert dropped == {"sky130_fd_sc_hd__fill_1": 2}
    assert set(_instances(text)) == {"ANTENNA_0", "tie_0", "slice_0", "odd_0"}
    # Only the left-out statements are removed; everything else is the original text.
    assert "FILLER" not in text and "fill_1" not in text
    for kept in ("sky130_fd_sc_hd__diode_2 ANTENNA_0 (", "sky130_fd_sc_hd__conb_1 tie_0 (", "odd_cell odd_0 (.VPWR(t));",
                 "module chip (VPWR, VGND, a);\n  inout VPWR; inout VGND; input a;\n  wire t;\n"):
        assert kept in text
    assert len(_POWERED) - len(text) == sum(len(m[0]) for m in re.finditer(
        r"[ ]*sky130_fd_sc_hd__fill_1 \\?FILLER_\d \(.*?\);", _POWERED, re.S))


@pytest.mark.parametrize("damage", ["missing model file", "no port list", "unknown cell", "empty netlist"])
def test_simulation_netlist_refuses_what_it_cannot_decide(damage):
    models, netlist = dict(_CELL_MODELS), _POWERED
    if damage == "missing model file":
        models.pop("cells.v")
    elif damage == "no port list":
        models["pads.v"] = models["pads.v"].replace("module odd_cell (VPWR);\n  input VPWR;", "module odd_cell;")
    elif damage == "unknown cell":
        netlist = netlist.replace("odd_cell odd_0", "mystery_cell odd_0")
    else:
        netlist = ""
    with pytest.raises(ValueError):
        power_up.simulation_netlist(netlist, models)


@pytest.mark.parametrize("value", [-1, 6.5, None, True, "6"])
def test_rise_time_argument_refuses_a_value_that_is_not_whole_ns(value):
    with pytest.raises(ValueError):
        power_up.plusarg(value)


def test_a_chip_record_of_another_design_is_not_this_runs_ring(tmp_path):
    # F1: an IP-route run of a project that still holds a chip preparation, or a
    # record with no chip config, gets no power-up phase (main's inputs).
    chip = tmp_path / "work/flow/chip"
    chip.mkdir(parents=True)
    (chip / "preparation.json").write_text(json.dumps(_preparation(_ring())))
    assert power_up.gls_plan(tmp_path, design="sha256_chip") is None
    (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "sha256_chip"}))
    assert power_up.gls_plan(tmp_path, design="sha256_core") is None
    assert power_up.gls_plan(tmp_path, design="sha256_chip") is not None


def test_unpowered_gls_never_runs_the_pad_wiring_check(tmp_path, monkeypatch):
    # F1: a netlist with supply-tied gpiov2 pads and no matching record is main's
    # unpowered run, not a refusal: the wiring check only guards the power-up phase.
    project, run = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    run.mkdir()
    bench, netlist, sdf = project / "tb.v", project / "chip.nl.v", project / "chip.sdf"
    bench.write_text("module tb; endmodule\n")
    netlist.write_text("module sha256_chip();\n sky130_ef_io__gpiov2_pad u_pad (.ENABLE_H(t), .TIE_HI_ESD(t));\nendmodule\n")
    sdf.write_text("(DELAYFILE)\n")
    monkeypatch.setattr(verify.shutil, "which", lambda name: "/bin/" + name)
    called = []
    monkeypatch.setattr(power_up, "validate_wiring", lambda *a: called.append(a))
    result = verify.gls(project, run, {"simulator": "icarus", "testbenches": [str(bench)]}, Commands(run),
                        state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
                        config={"DESIGN_NAME": "sha256_chip"})
    assert called == []
    assert "pad-ring" not in result["detail"] and "power-up" not in result["detail"], result["detail"]


def test_a_supply_only_cell_with_behaviour_stays_simulated():
    # F2: every port a declared supply is not enough; the model must also do nothing.
    models = dict(_CELL_MODELS)
    models["joiner.v"] = """
module joiner_slice (VCCHIB, VCCD);
  inout VCCHIB; inout VCCD;
  assign VCCHIB = VCCD;
endmodule
module joiner_slice ();
  supply1 VCCHIB; supply1 VCCD;
endmodule
module wrapped_fill (VPWR);
  input VPWR;
  joiner_slice base (.VCCHIB(VPWR), .VCCD(VPWR));
endmodule
module wrapped_fill ();
  supply1 VPWR;
endmodule
"""
    netlist = _POWERED.replace("endmodule", "  joiner_slice j0 (.VCCHIB(VPWR), .VCCD(VPWR));\n"
                               "  wrapped_fill w0 (.VPWR(VPWR));\nendmodule")
    text, dropped = power_up.simulation_netlist(netlist, models)
    assert dropped == {"sky130_fd_sc_hd__fill_1": 2}
    assert "joiner_slice j0" in text and "wrapped_fill w0" in text


@pytest.mark.parametrize("drift", [None, "missing", "different cell", "extra active", "extra empty"])
def test_the_simulated_powered_netlist_must_be_the_sdf_netlist(drift):
    # F3: the SDF is written for the State netlist; the powered copy must hold the same active instances.
    simulated, _ = power_up.simulation_netlist(_POWERED, _CELL_MODELS)
    annotated = ("module chip (a);\n input a;\n"
                 " sky130_fd_sc_hd__diode_2 ANTENNA_0 (.DIODE(a));\n sky130_fd_sc_hd__conb_1 tie_0 (.HI(t), .LO());\n"
                 " sky130_ef_io__connect_vcchib_vccd_and_vswitch_vddio_slice_20um slice_0 (.VCCHIB(VPWR), .VCCD(VPWR), .VSWITCH(VPWR), .VDDIO(VPWR));\n"
                 " odd_cell odd_0 (.VPWR(t));\nendmodule\n")
    models = dict(_CELL_MODELS)
    models["corner.v"] = "module corner_cell (AMUX);\n  inout AMUX;\nendmodule\n"
    if drift == "missing":
        annotated = annotated.replace("endmodule", " sky130_fd_sc_hd__conb_1 tie_1 (.HI(u));\nendmodule")
    elif drift == "different cell":
        simulated = simulated.replace("sky130_fd_sc_hd__conb_1 tie_0", "sky130_fd_sc_hd__diode_2 tie_0")
    elif drift == "extra active":
        simulated = simulated.replace("endmodule", "  sky130_fd_sc_hd__conb_1 tie_9 (.HI(v));\nendmodule")
    elif drift == "extra empty":
        simulated = simulated.replace("endmodule", "  corner_cell corner_0 (.AMUX(w));\nendmodule")
    if drift in (None, "extra empty"):
        power_up.check_sdf_netlist(simulated, annotated, models)
    else:
        with pytest.raises(ValueError, match="does not match the netlist its SDF"):
            power_up.check_sdf_netlist(simulated, annotated, models)
