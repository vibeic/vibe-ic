"""The formal row proves every primary output known after the documented reset (Yosys xprop + SBY)."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

RTL = """module dut(input clk, input rst_n, input d, output reg q, output o);
  reg [1:0] s;
  reg spare;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin q <= 0; s <= 0; end
    else begin q <= d ^ s[0]; s <= {s[0], d}; end
  always @(posedge clk) if (rst_n) spare <= d;
  assign o = q & s[1] SPARE;
endmodule
"""


def _project(tmp_path, *, defect, cycles=None):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    waveform = {"clock_and_reset_waveform": {"clocks": [{"name": "clk", "edge": "posedge"}], "resets": [{"name": "rst_n", "polarity": "active_low"}]}}
    if cycles is not None:
        waveform["timing_constants"] = {"reset_release_cycles": cycles}
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps(waveform))
    rtl = tmp_path / "dut.v"
    rtl.write_text(RTL.replace("SPARE", "^ spare" if defect else ""))
    return rtl


def _native():
    if any(shutil.which(tool) is None for tool in ("yosys", "sby")):
        from _tool_probes import skip_not_verified
        skip_not_verified("X-after-reset proof needs yosys/sby", "Run in the pinned EDA image")


def test_documented_reset_levels_and_cycles(tmp_path):
    from formal_x_after_reset import documented_reset

    _project(tmp_path, defect=False, cycles=3)
    assert documented_reset(tmp_path) == ({"rst_n": {0}}, 3)


def test_wrapper_holds_reset_then_asserts_every_mask():
    from formal_x_after_reset import wrapper

    text, labels = wrapper("dut", [("clk", 1), ("rst_n", 1), ("d", 1)], [("q", 1), ("s", 2)], {"rst_n": 0}, 2)
    assert "vibeic_xr_cycles >= 2" in text
    assert "vibeic_xr_released ? \\rst_n  : {1{1'b0}}" in text
    assert ".\\clk (\\clk )" in text and ".\\s_x (vibeic_xr_x_1)" in text
    assert labels == {"known_0": "q", "known_1": "s"}
    assert text.count("assert (") == 2


@pytest.mark.parametrize("defect", [False, True])
def test_native_x_after_reset(tmp_path, defect):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=defect)
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["status"] == ("FAIL" if defect else "PASS"), result
    assert row["native_status"] == row["status"]
    assert row["reset"] == {"levels": {"rst_n": 0}, "cycles": 1}
    if defect:
        assert row["unknown_after_reset"] and set(row["unknown_after_reset"]) <= {"o", "spare"}, row


@pytest.mark.parametrize("observable", [False, True])
def test_native_unreset_datapath_flop_fails_only_when_observable(tmp_path, observable):
    """A minimal-reset design: `data` has no reset and is loaded before `valid` lets it out."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    gate = "1'b1" if observable else "valid"
    rtl.write_text(f"""module dut(input clk, rst_n, d, output q);
  reg load, valid, data;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin load <= 0; valid <= 0; end
    else begin load <= 1; valid <= load; end
  always @(posedge clk) if (load) data <= d;
  assign q = {gate} & data;
endmodule
""")
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["checked_signals"] == 1, result
    assert row["status"] == ("FAIL" if observable else "PASS"), result
    assert row["unknown_after_reset"] == (["q"] if observable else []), result


def test_native_unreset_control_flop_still_fails_at_its_output(tmp_path):
    """A mode flop left out of the reset holds its power-up value and steers an output: FAIL."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    rtl.write_text("""module dut(input clk, rst_n, d, set, output busy);
  reg q, mode;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 0; else q <= d;
  always @(posedge clk) if (set) mode <= d;
  assign busy = mode & q;
endmodule
""")
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["busy"], result


def test_induction_step_failure_is_not_an_unknown_output():
    from formal_x_after_reset import unknown_after_reset

    log = ("SBY engine_0.induction: ##   0:00:02  Assert failed in vibeic_x_after_reset: known_1\n"
           "SBY engine_0.basecase: ##   0:00:00  Assert failed in vibeic_x_after_reset: known_0\n")
    labels = {"known_0": "o_wen", "known_1": "pwm_out"}
    assert unknown_after_reset(log, labels, "PASS") == []
    assert unknown_after_reset(log, labels, "FAIL") == ["o_wen"]


_BUS = """module dut(input clk, rst_n, d, go, output reg we, output reg [1:0] addr);
  reg [1:0] a;
  always @(posedge clk) if (go) a <= {d, d};
  STROBE
  always @(posedge clk) addr <= PAYLOAD;
endmodule
"""
_RESET_STROBE = "always @(posedge clk or negedge rst_n) if (!rst_n) we <= 0; else we <= go;"


@pytest.mark.parametrize("case, strobe, payload, declared, status, unknown", [
    ("payload X only while strobe inactive", _RESET_STROBE, "go ? {d, d} : a", True, "PASS", []),
    ("payload X while strobe active", _RESET_STROBE, "a", True, "FAIL", ["addr"]),
    # An unknown strobe never proves its payload inactive, so both fail.
    ("strobe itself X", "always @(posedge clk) if (go) we <= d;", "go ? {d, d} : a", True, "FAIL", ["addr", "we"]),
    ("no declared strobe relation", _RESET_STROBE, "go ? {d, d} : a", False, "FAIL", ["addr"]),
])
def test_native_payload_is_qualified_only_by_its_declared_strobe(tmp_path, case, strobe, payload, declared,
                                                                 status, unknown):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    rtl.write_text(_BUS.replace("STROBE", strobe).replace("PAYLOAD", payload))
    (tmp_path / "plugin_output").mkdir()
    interface = {"bus": {"write_enable": "we", "write_address": "addr"}} if declared else {}
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(interface))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == status and row["unknown_after_reset"] == unknown, (case, row)
    assert row["payload_qualified_by_strobe"] == ({"addr": "we"} if declared else {}), case


def test_payload_strobes_come_from_the_declared_interface_roles(tmp_path):
    from formal_x_after_reset import payload_strobes

    (tmp_path / "plugin_output").mkdir()
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps({"sram": {
        "write_enable": "o_we", "write_address": "o_wa", "write_data": "o_wd",
        "read_address": "o_ra", "read_data": "i_rd"}, "bus": {"cmd_valid": "v", "cmd_valid_active": "low",
        "cmd_data": "p"}}))
    found = payload_strobes(tmp_path, ["o_we", "o_wa", "o_wd", "o_ra", "v", "p"])
    assert found == {"o_wa": ("o_we", 1), "o_wd": ("o_we", 1), "p": ("v", 0)}


_CPU = """module dut(input clk, rst_n, go, input [31:0] instr, output reg we, output reg [7:0] wd);
  reg [7:0] junk;
  reg [31:0] ir;
  reg v;
  always @(posedge clk) if (!go && instr[0]) junk <= instr[15:8];
  always @(posedge clk)
    if (!rst_n) begin v <= 0; we <= 0; wd <= 0; end
    else begin
      v <= go; ir <= instr;
      we <= v && (BAD || ir[6:0] == 7'h23);
      wd <= (v && BAD) ? junk : ir[31:24];
    end
endmodule
"""


def _cpu_project(tmp_path, bad, *, bind=True, docs="| Base ISA | RV32I |\n"):
    rtl = _project(tmp_path, defect=False)
    rtl.write_text(_CPU.replace("BAD", bad))
    declaration = {"isa_extensions": ["I"], "bus": {"write_enable": "we", "write_data": "wd"}}
    if bind:
        declaration["instruction_fetch"] = {"data": "ir", "valid": "v"}
    (tmp_path / "plugin_output").mkdir()
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    (tmp_path / "input/docs").mkdir(parents=True)
    (tmp_path / "input/docs/L2_architecture.md").write_text(docs)
    return rtl


@pytest.mark.parametrize("case, bad, bind, status, unknown", [
    ("X only on an illegal encoding, convention applied", "(ir[1:0] == 2'b00)", True, "PASS", []),
    ("X only on an illegal encoding, no fetch binding", "(ir[1:0] == 2'b00)", False, "FAIL", ["wd"]),
    ("X on a legal instruction stays FAIL", "(ir[6:0] == 7'h33)", True, "FAIL", ["wd"]),
])
def test_native_declared_isa_fetch_convention(tmp_path, case, bad, bind, status, unknown):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _cpu_project(tmp_path, bad, bind=bind)
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["status"] == status and row["unknown_after_reset"] == unknown, (case, row)
    convention = row["instruction_stream_convention"]
    if bind:
        assert convention["convention"] == "processor_instruction_stream_in_declared_isa", convention
        assert convention["data"] == "ir" and convention["base"] == "rv32", convention
        assert convention["vacuity_cover"] == "PASS", convention
        assert "under disclosed convention" in result["detail"]
    else:
        assert convention["applied"] is False


_LSU = """module dut(input clk, rst_n, go, input [31:0] instr, output reg we, output reg [7:0] wd);
  reg [7:0] junk;
  reg [31:0] ir;
  reg v, dv;
  reg [1:0] da;
  always @(posedge clk) if (!go && instr[0]) junk <= instr[15:8];
  always @(posedge clk) if (go) ir <= instr;
  always @(posedge clk)
    if (!rst_n) begin v <= 0; dv <= 0; we <= 0; wd <= 0; end
    else begin
      v <= go;
      dv <= v && ir[6:0] == 7'h23;
      da <= ir[8:7];
      we <= dv;
      wd <= (dv && ir[14:12] == 3'b010 && da != 0) ? junk : 8'h00;
    end
endmodule
"""


@pytest.mark.parametrize("declared_access, status", [(True, "PASS"), (False, "FAIL")])
def test_native_misaligned_store_is_excluded_only_at_declared_data_access(tmp_path, declared_access, status):
    """X only on a misaligned sw: excluded by the EEI clause when the data-bus address is declared."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _cpu_project(tmp_path, "1'b0")
    rtl.write_text(_LSU)
    declaration = json.loads((tmp_path / "plugin_output/declaration.json").read_text())
    if declared_access:
        declaration["data_access"] = {"address": "da", "valid": "dv"}
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == status, row
    convention = row["instruction_stream_convention"]
    assert convention["alignment"]["applied"] is True
    assert ("load/store effective address naturally aligned" in convention["alignment"]["expressed"]) is declared_access
    if declared_access:
        assert convention["vacuity_cover"] == "PASS"


def test_eei_exclusions_switch_off_on_declared_misaligned_behaviour_or_trap(tmp_path):
    from formal_x_after_reset import instruction_fetch_assumption

    _cpu_project(tmp_path, "1'b0")
    assert instruction_fetch_assumption(tmp_path)["alignment"]["applied"] is True
    (tmp_path / "input/docs/L2_architecture.md").write_text("| Base ISA | RV32I |\nMisaligned loads are supported in hardware.\n")
    assert "misaligned" in instruction_fetch_assumption(tmp_path)["alignment"]["reason"]
    (tmp_path / "input/docs/L2_architecture.md").write_text("| Base ISA | RV32I |\n")
    declaration = json.loads((tmp_path / "plugin_output/declaration.json").read_text())
    declaration["WITH_CSR"] = 1
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    assert "trap" in instruction_fetch_assumption(tmp_path)["alignment"]["reason"]


def test_fetch_convention_needs_declared_isa_binding_and_no_trap_promise(tmp_path):
    from formal_x_after_reset import instruction_fetch_assumption

    _cpu_project(tmp_path, "1'b0")
    applied = instruction_fetch_assumption(tmp_path)
    assert applied["document_lines"] == ["L2_architecture.md:1"]
    assert {row["name"] for row in applied["encodings"]} >= {"add", "sw", "ecall"}
    assert "fence.i" not in {row["name"] for row in applied["encodings"]}
    (tmp_path / "input/docs/L2_architecture.md").write_text(
        "| Base ISA | RV32I |\nIllegal instructions raise an illegal-instruction exception.\n")
    assert "promise" in instruction_fetch_assumption(tmp_path)["not_applied"]
    (tmp_path / "input/docs/L2_architecture.md").write_text("| Base ISA | RV32I |\n")
    declaration = json.loads((tmp_path / "plugin_output/declaration.json").read_text())
    declaration["isa_extensions"] = ["I", "Xvendor"]
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    assert "Xvendor" in instruction_fetch_assumption(tmp_path)["not_applied"]


def test_no_documented_reset_forms_no_proof(tmp_path):
    from formal_x_after_reset import prove

    called = []
    result = prove(tmp_path, tmp_path, None, lambda: called.append(1))
    assert result["row"] is None and not called
    assert "declare no reset" in result["detail"]


def test_formal_row_counts_x_after_reset(tmp_path):
    _native()
    from flow_native_adapters import Commands, formal
    from formal_x_after_reset import KEY

    rtl = _project(tmp_path, defect=True)
    deck = tmp_path / "dut.sby"
    deck.write_text(f"""[options]
mode prove

[engines]
abc pdr

[script]
read_verilog -formal dut.v
prep -top dut

[files]
{rtl}
""")
    directory = tmp_path / "native"
    directory.mkdir()
    result = formal(tmp_path, directory, {"top": "dut", "rtl": [str(rtl)], "properties": [str(deck)]},
                    Commands(directory))
    rows = {row["name"]: row for row in result["native_steps"]}
    assert rows["SymbiYosys.x_after_reset"]["status"] == "FAIL", result
    assert result["metrics"]["unproved_required_properties"] == 1, result
    assert KEY in result["metrics"]["proof_partition_coverage"]["observed"], result


@pytest.mark.parametrize("defect", [False, True])
def test_native_gated_clock_x_after_reset(tmp_path, defect):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=defect)
    rtl.write_text(rtl.read_text().replace("posedge clk", "posedge gated_clk").replace(
        "  reg [1:0] s;", "  reg enable;\n  always @* if (!rst_n) enable = 0; else if (!clk) enable = d;\n  wire gated_clk = clk & enable;\n  reg [1:0] s;"))
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    assert result["row"]["status"] == ("FAIL" if defect else "PASS"), result


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize("cycles", [1, 2])
def test_native_reset_propagation_needs_two_clock_cycles(tmp_path, sync, cycles):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False, cycles=cycles)
    if sync:
        text = """module dut(input clk, rst_n, output reg a,b);
        always @(posedge clk) if (!rst_n) begin a<=0; b<=a; end
        endmodule"""
    else:
        text = """module dut(input clk, rst_n, output reg a,b,c);
        always @(posedge clk or negedge rst_n) if (!rst_n) a<=0; else a<=1;
        always @(posedge clk) begin b<=a; c<=b; end
        endmodule"""
    rtl.write_text(text)
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    assert result["row"]["status"] == ("FAIL" if cycles == 1 else "PASS"), result


@pytest.mark.parametrize("typo_only", [False, True])
@pytest.mark.parametrize("defect", [False, True])
def test_native_reset_ports_are_scoped_to_selected_top(tmp_path, typo_only, defect):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=defect)
    path = tmp_path / "phase1/generated_docs/L8_TIMING_WAVEFORM.json"
    document = json.loads(path.read_text())
    resets = document["clock_and_reset_waveform"]["resets"]
    if typo_only:
        resets[0]["name"] = "rst_n_typo"
    else:
        resets.append({"name": "chip_reset_n", "polarity": "active_low"})
    path.write_text(json.dumps(document))
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["status"] == ("NOT_MEASURED" if typo_only else "FAIL" if defect else "PASS"), result
    assert row["out_of_scope_resets"] == [{"name": "rst_n_typo" if typo_only else "chip_reset_n",
        "reason": "Not an input of selected proof top dut."}]
    if typo_only:
        assert not (work / "x_after_reset/x_after_reset.sby").exists()
    else:
        assert row["reset"]["levels"] == {"rst_n": 0}
        assert "OUT OF THIS PROOF SCOPE" in result["detail"]


@pytest.mark.parametrize("declaration, bus, conflict, diagnostic", [
    ("aux_rts_n", False, False, "possible top input aux_rst_n"),
    ("AUX_RST_N", False, False, "possible top input aux_rst_n"),
    ("aux_rst_n[2]", True, False, "indexed reset of top input aux_rst_n"),
    ("aux_rst_n[2]", True, True, "indexed reset of top input aux_rst_n"),
])
def test_native_ambiguous_second_reset_refuses_proof(
    tmp_path, declaration, bus, conflict, diagnostic,
):
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    port = "input [3:2] aux_rst_n" if bus else "input aux_rst_n"
    bit = "aux_rst_n[2]" if bus else "aux_rst_n"
    rtl.write_text(f"""
module dut(input clk, rst_n, d, {port}, output q);
  reg state;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) state <= 0; else state <= d;
  assign q = !{bit} ? 1'b0 : state;
endmodule
""")
    path = tmp_path / "phase1/generated_docs/L8_TIMING_WAVEFORM.json"
    document = json.loads(path.read_text())
    resets = document["clock_and_reset_waveform"]["resets"]
    resets.append({"name": declaration, "polarity": "active_high" if conflict else "active_low"})
    if conflict:
        resets.append({"name": "aux_rst_n", "polarity": "active_low"})
    path.write_text(json.dumps(document))
    work = tmp_path / "native"
    work.mkdir()

    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))

    assert result["row"]["status"] == "NOT_MEASURED", result
    assert declaration in result["detail"] and diagnostic in result["detail"]
    assert not (work / "x_after_reset/x_after_reset.sby").exists()
