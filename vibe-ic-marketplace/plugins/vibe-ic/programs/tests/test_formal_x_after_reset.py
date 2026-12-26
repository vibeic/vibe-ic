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
    # Fully reset: the flop-strengthened proof decides. The unreset spare flop
    # refutes the strengthened property, and the outputs-only proof decides.
    assert (row["flop_lemma_proof"]["status"] == "PASS") is (not defect), row
    assert row["checked_signals"] == 2, row
    if defect:
        assert row["unknown_after_reset"] and set(row["unknown_after_reset"]) <= {"o", "spare"}, row


@pytest.mark.parametrize("observable", [False, True])
@pytest.mark.parametrize("guarded", [False, True])
def test_native_unreset_datapath_flop_fails_only_when_observable(tmp_path, observable, guarded):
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
    if guarded:
        if not shutil.which("bitwuzla"):
            pytest.skip("Bitwuzla required")
        formal = tmp_path / "phase2/stage1/formal"
        formal.mkdir(parents=True)
        (formal / "x_after_reset_lemmas.json").write_text(json.dumps([
            {"unless": {"valid": 0}, "flops": ["data"]},
            {"when": {"valid": 1}, "then": {"load": 1}},
        ]))
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["checked_signals"] == 1, result
    assert (row["flop_lemma_proof"]["status"] == "PASS") is (guarded and not observable), result
    assert row["status"] == ("FAIL" if observable else "PASS"), result
    assert row["unknown_after_reset"] == (["q"] if observable else []), result


@pytest.mark.parametrize("observable", [False, True])
def test_native_undriven_net_is_x(tmp_path, observable):
    """An undriven net is X: every flop is reset, yet the output reads the net at cycle 40."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    rtl.write_text(f"""module dut(input clk, rst_n, output reg o);
  reg [5:0] cnt;
  wire w;
  always @(posedge clk or negedge rst_n) if (!rst_n) cnt <= 0; else if (cnt != 6'd63) cnt <= cnt + 1;
  always @(posedge clk or negedge rst_n) if (!rst_n) o <= 0; else o <= (cnt == 6'd40) ? {"w" if observable else "1'b1"} : 1'b0;
endmodule
""")
    work = tmp_path / "native"
    work.mkdir()
    result = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))
    row = result["row"]
    assert row["status"] == ("FAIL" if observable else "PASS"), result
    assert row["unknown_after_reset"] == (["o"] if observable else []), result


def test_native_lemma_error_falls_back_to_the_outputs_only_proof(tmp_path, monkeypatch):
    _native()
    import formal_x_after_reset
    from flow_native_adapters import Commands

    def broken(*args, **kwargs):
        raise RuntimeError("lemma broke")

    monkeypatch.setattr(formal_x_after_reset, "_flop_lemma_proof", broken)
    rtl = _project(tmp_path, defect=True)
    work = tmp_path / "native"
    work.mkdir()
    row = formal_x_after_reset.prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["flop_lemma_proof"]["status"] == "NOT_MEASURED" and "lemma broke" in row["flop_lemma_proof"]["error"], row
    assert row["status"] == "FAIL" and row["native_status"] == "FAIL", row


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
    interface = {"bus": {"write_enable": "we", "write_enable_active": "high", "write_address": "addr"}} if declared else {}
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
        "write_enable": "o_we", "write_enable_active": "high", "write_address": "o_wa", "write_data": "o_wd",
        "read_address": "o_ra", "read_data": "i_rd"}, "bus": {"cmd_valid": "v", "cmd_valid_active": "low",
        "cmd_data": "p"}, "aux": {"put_strobe": "s", "put_data": "q"}}))
    found = payload_strobes(tmp_path, ["o_we", "o_wa", "o_wd", "o_ra", "v", "p", "s", "q"])
    # "aux" declares no polarity for its strobe: there is no default, so q is not qualified.
    assert found == {"o_wa": ("o_we", 1), "o_wd": ("o_we", 1), "p": ("v", 0)}


_LOW_STROBE = """module dut(input clk, rst_n, go, d, output reg we_n, output reg [1:0] wd);
  reg [1:0] a;
  always @(posedge clk) if (go & d & !go) a <= {d, d};
  always @(posedge clk) if (!rst_n) we_n <= 1; else we_n <= !go;
  always @(posedge clk) if (!rst_n) wd <= 0; else wd <= go ? a : 2'b00;
endmodule
"""


@pytest.mark.parametrize("polarity", [None, "low"])
def test_native_active_low_strobe_without_declared_polarity_is_not_qualified(tmp_path, polarity):
    """Review probe P5: wd is X while the active-low we_n is active; no default polarity may hide it."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    rtl.write_text(_LOW_STROBE)
    bus = {"write_enable": "we_n", "write_data": "wd"}
    if polarity:
        bus["write_enable_active"] = polarity
    (tmp_path / "plugin_output").mkdir()
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps({"bus": bus}))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["wd"], row
    assert row["payload_qualified_by_strobe"] == ({"wd": "we_n"} if polarity else {}), row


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
    declaration = {"isa_extensions": ["I"], "bus": {"write_enable": "we", "write_enable_active": "high", "write_data": "wd"}}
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


_PC = """module dut(input clk, rst_n, go, input [31:0] instr, output reg [3:0] pc, output reg we);
  always @(posedge clk) if (go) pc <= pc + 4'd4;
  always @(posedge clk) if (!rst_n) we <= 0; else we <= go;
endmodule
"""


@pytest.mark.parametrize("bind", [False, True])
def test_native_bound_primary_output_is_still_checked(tmp_path, bind):
    """Review probe P4: pc is an unreset primary output; binding it as the fetch address must not hide it."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _cpu_project(tmp_path, "1'b0")
    rtl.write_text(_PC)
    declaration = {"isa_extensions": ["I"]}
    if bind:
        declaration["instruction_fetch"] = {"data": "instr", "valid": "go", "address": "pc"}
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["pc"], row
    assert row["checked_signals"] == 2, row


def test_wrapper_checks_a_bound_signal_that_is_a_primary_output():
    """A bound primary output keeps its assertion; it is read from the fetch wires, connected once."""
    from formal_x_after_reset import wrapper

    fetch = {"signals": {"data": "ir", "valid": "v", "address": "pc"},
             "encodings": [{"name": "add", "match": "0x00000033", "mask": "0xfe00707f"}],
             "alignment": {"fetch_alignment_bytes": 4}}
    text, labels = wrapper("dut", [("clk", 1), ("rst_n", 1)], [("pc", 4), ("we", 1)], {"rst_n": 0}, 1,
                           fetch=fetch, exposed=[("ir", 32), ("v", 1), ("pc", 4)])
    assert labels == {"known_0": "pc", "known_1": "we"}
    assert text.count(".\\pc_x (") == 1 and ".\\pc_x (vibeic_xr_fetch_address_x)" in text
    assert "wire [3:0] vibeic_xr_x_0 = vibeic_xr_fetch_address_x;" in text
    assert "known_0: assert (vibeic_xr_x_0 == 0);" in text


_PIPE = """module dut(input clk, rst_n, go, input [31:0] instr, output reg we, output reg [7:0] wd);
  reg [7:0] junk;
  reg [31:0] ir, ir2;
  reg v, v2, dv;
  reg [1:0] da;
  reg [2:0] df;
  always @(posedge clk) if (!go && instr[0]) junk <= instr[15:8];
  always @(posedge clk) if (go) ir <= instr;
  always @(posedge clk) begin ir2 <= ir; da <= ir2[8:7]; df <= ir2[14:12]; end
  always @(posedge clk)
    if (!rst_n) begin v <= 0; v2 <= 0; dv <= 0; we <= 0; wd <= 0; end
    else begin
      v <= go; v2 <= v;
      dv <= v2 && ir2[6:0] == 7'h23;
      we <= dv;
      wd <= (dv && df == 3'b000 && da == 2'b01 && v2 && ir2[6:0] == 7'h23 && ir2[14:12] == 3'b010) ? junk : 8'h00;
    end
endmodule
"""


def test_native_pipelined_legal_store_writing_x_fails_with_data_access_declared(tmp_path):
    """Review probe P6: a legal, aligned sb x0,1(x0) followed by a sw writes X; a data_access binding excludes nothing."""
    _native()
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _cpu_project(tmp_path, "1'b0")
    rtl.write_text(_PIPE)
    declaration = json.loads((tmp_path / "plugin_output/declaration.json").read_text())
    declaration["data_access"] = {"address": "da", "valid": "dv"}
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(declaration))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["wd"], row
    assert row["instruction_stream_convention"]["convention"] == "processor_instruction_stream_in_declared_isa", row
    assert not any("load/store" in item for item in row["assumptions"]), row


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
    # Prove q's reset value so the separate X on o is the only failed task.
    deck = tmp_path / "dut.sby"
    deck.write_text(f"""[options]
mode prove

[engines]
abc pdr

[script]
read_verilog -formal dut.v reset_check.v
prep -top reset_check

[files]
{rtl}

[file reset_check.v]
module reset_check(input clk, rst_n, d);
  wire q;
  dut u(.clk(clk), .rst_n(rst_n), .d(d), .q(q));
  always @(posedge clk) if (!$initstate && !$past(rst_n)) assert (!q);
endmodule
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


def test_guarded_flop_masks_leave_outputs_unconditional():
    from formal_x_after_reset import wrapper
    args = ("dut", [("rst_n", 1)], [("out", 1), ("valid", 1), ("data", 8)], {"rst_n": 0}, 1)
    rules = [{"unless": {"valid": 0}, "flops": ["data"]}]
    text, _ = wrapper(*args, lemmas=rules, outputs={"out"})
    assert "known_0: assert (vibeic_xr_x_0 == 0);" in text
    assert "known_2: assert (vibeic_xr_x_2 == 0 || ((vibeic_xr_x_1 == 0 && vibeic_xr_d_1 == 0)));" in text
    assert "assume" not in text
    rules[0]["flops"] = ["out"]
    with pytest.raises(ValueError):
        wrapper(*args, lemmas=rules, outputs={"out"})


def test_conditional_flop_invariant_needs_known_values():
    from formal_x_after_reset import wrapper

    args = ("dut", [("rst_n", 1)], [("out", 1), ("a", 1), ("b", 2), ("c", 1), ("d", 2)], {"rst_n": 0}, 1)
    rules = [{"unless": {"a": 0, "b": 2}, "flops": ["c"]},
             {"when": {"a": 1, "b": 2}, "then": {"c": 0, "d": 3}}]
    text, _ = wrapper(*args, lemmas=rules, outputs={"out"})
    assert "known_0: assert (vibeic_xr_x_0 == 0);" in text
    assert ("known_3: assert (vibeic_xr_x_3 == 0 || "
            "((vibeic_xr_x_1 == 0 && vibeic_xr_d_1 == 0) && "
            "(vibeic_xr_x_2 == 0 && vibeic_xr_d_2 == 2)));" in text)
    assert ("assert (((vibeic_xr_x_1 == 0 && vibeic_xr_d_1 != 1) || "
            "(vibeic_xr_x_2 == 0 && vibeic_xr_d_2 != 2)) || "
            "((vibeic_xr_x_3 == 0 && vibeic_xr_d_3 == 0) && "
            "(vibeic_xr_x_4 == 0 && vibeic_xr_d_4 == 3)));" in text)
    assert "assume" not in text


@pytest.mark.parametrize("case", ["unknown_guard", "unknown_consequent", "unknown_antecedent"])
def test_native_conditional_flop_invariant_rejects_unknown_values(tmp_path, case):
    """Output is independently safe, but X-valued internal hints cannot be proved."""
    _native()
    if not shutil.which("bitwuzla"):
        pytest.skip("Bitwuzla required")
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    rtl.write_text("""module dut(input clk, rst_n, d, v, output q);
  reg load, ready, data, valid;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin load <= 0; ready <= 0; end
    else begin load <= 1; ready <= load; end
  always @(posedge clk) if (load) begin data <= d; valid <= v; end
  assign q = ready & (data ^ valid);
endmodule
""")
    hints = [{"unless": {"ready": 0}, "flops": ["valid"]}]
    if case == "unknown_guard":
        hints += [{"unless": {"valid": 0}, "flops": ["data"]}]
    else:
        hints += [{"unless": {"ready": 0}, "flops": ["data"]}]
        if case == "unknown_consequent":
            hints += [{"when": {"ready": 0}, "then": {"data": 0}}]
        else:
            hints += [{"when": {"valid": 1}, "then": {"ready": 1}}]
    formal = tmp_path / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    (formal / "x_after_reset_lemmas.json").write_text(json.dumps(hints))
    work = tmp_path / "native"
    work.mkdir()
    row = prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))["row"]
    assert row["flop_lemma_proof"]["status"] == "FAIL", row
    assert row["status"] == row["native_status"] == "PASS", row
    assert row["unknown_after_reset"] == [] and row["checked_signals"] == 1, row


@pytest.mark.parametrize("stale, fallback, rc, expected", [
    ("flop_lemmas/proof", None, 127, "NOT_MEASURED"),
    ("proof", None, 127, "NOT_MEASURED"),
    ("flop_lemmas/proof", "FAIL", 2, "FAIL"),
    ("flop_lemmas/proof", "PASS", 0, "PASS"),
])
def test_sby_reentry_does_not_reuse_pass(tmp_path, stale, fallback, rc, expected):
    from types import SimpleNamespace
    from formal_x_after_reset import prove

    rtl = _project(tmp_path, defect=False)
    work = tmp_path / "work"
    old = work / "x_after_reset" / stale
    old.mkdir(parents=True)
    (old / "status").write_text("PASS 0 0")
    attempts = []

    def run(args, cwd):
        if args[0] == "sby":
            attempts.append(args[3].relative_to(work / "x_after_reset").as_posix())
            if attempts[-1] == "proof" and fallback:
                args[3].mkdir(exist_ok=True)
                (args[3] / "status").write_text(fallback)
                return SimpleNamespace(returncode=rc)
            return SimpleNamespace(returncode=127)
        assert args[0] == "yosys"
        inputs = ("clk", "rst_n", "d")
        for name, outputs in (("before_expose", ("q", "o")), ("xprop", ("q_x", "o_x", "q_d", "o_d"))):
            ports = {pin: {"direction": "input" if pin in inputs else "output", "bits": [i]}
                     for i, pin in enumerate(inputs + outputs, 2)}
            (cwd / f"design_{name}.json").write_text(json.dumps({"modules": {"dut": {"ports": ports}}}))
        (cwd / "design_xprop.il").touch()
        return SimpleNamespace(returncode=0)

    row = prove(tmp_path, work, SimpleNamespace(run=run), lambda: ([rtl], "dut", {}))["row"]
    assert row["flop_lemma_proof"]["status"] == "NOT_MEASURED"
    assert row["status"] == expected
    assert row["exit_code"] == rc
    assert attempts == ["flop_lemmas/proof", "proof"]


@pytest.mark.parametrize("rc, fresh, expected", [
    (0, None, "NOT_MEASURED"),
    (127, "PASS", "NOT_MEASURED"),
    (2, "FAIL", "FAIL"),
    (0, "PASS", "PASS"),
])
def test_sby_reentry_cover_status(tmp_path, rc, fresh, expected):
    from types import SimpleNamespace
    from formal_x_after_reset import _run_sby

    cover = tmp_path / "cover"
    cover.mkdir()
    status = cover / "status"
    status.write_text("PASS 0 0")

    def run(args, cwd):
        assert not status.exists()
        if fresh:
            status.write_text(f"{fresh} 0 0")
        return SimpleNamespace(returncode=rc)

    _, verdict = _run_sby(SimpleNamespace(run=run), cover, tmp_path / "cover.sby")
    assert verdict == expected
BUS = """module gate(input clk, en, output gclk);
  reg latched;
  always @* if (!clk) latched = en;
  assign gclk = clk & latched;
endmodule
module dut(input clk, rst_n, start, gnt, rvalid, input [3:0] d, output req, output [3:0] addr, output reg [3:0] q);
  reg busy, granted;
  reg [3:0] tag;
  wire c;
  CLOCK
  always @(posedge c or negedge rst_n)
    if (!rst_n) begin busy <= 0; granted <= 0; q <= 0; end
    else begin
      if (busy ? gnt : start) busy <= !busy;
      granted <= busy & gnt;
      if (rvalid) q <= CAPTURE;
    end
  always @(posedge c) if (LOAD) tag <= d;
  assign req = busy;
  assign addr = ADDRESS;
endmodule
"""
BUS_DECLARATION = {
    "memory": {"bus_request": "req", "bus_request_active": "high", "bus_address": "addr"},
    "delayed_response_channels": [{"request": "req", "grant": "gnt", "response": "rvalid", "reset": "rst_n",
                                   "source": "bus.md: one reply per accepted request"}]}
BUS_HELPERS = {
    "signals": {"asking": "busy", "owed": {"outstanding_replies": "rvalid"}},
    "known_when": [{"signal": "tag", "when": "asking || owed != 0"}],
    "invariants": [{"holds": "owed <= 7"}]}


def _bus(tmp_path, *, gated=False, late_tag=False, helpers=None):
    rtl = _project(tmp_path, defect=False)
    rtl.write_text(BUS.replace("CLOCK", "gate g(clk, 1'b1, c);" if gated else "assign c = clk;")
                   .replace("LOAD", "granted" if late_tag else "start && !busy")
                   .replace("ADDRESS", "4'd0" if late_tag else "tag")
                   .replace("CAPTURE", "granted ? d : tag" if late_tag else "tag"))
    (tmp_path / "plugin_output").mkdir()
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps(BUS_DECLARATION))
    if helpers is not None:
        (tmp_path / "phase2/stage1/formal").mkdir(parents=True)
        (tmp_path / "phase2/stage1/formal/x_after_reset_helpers.json").write_text(json.dumps(helpers))
    return rtl


def _prove(tmp_path, rtl):
    from flow_native_adapters import Commands
    from formal_x_after_reset import prove

    work = tmp_path / "native"
    work.mkdir()
    return prove(tmp_path, work, Commands(work), lambda: ([rtl], "dut", {}))


def test_native_reply_owed_across_a_reset_is_not_assumed_away(tmp_path):
    """`tag` is loaded one cycle after the grant, with a bypass for the earliest reply.
    A reset in that cycle keeps it X while the bus still owes the reply, and the
    reply then shows it at q. Without a reset in flight, no legal reply shows X."""
    _native()
    result = _prove(tmp_path, _bus(tmp_path, late_tag=True))
    assert result["row"]["status"] == "FAIL", result
    assert result["row"]["unknown_after_reset"] == ["q"], result


@pytest.mark.parametrize("gated", [False, True])
def test_native_declared_replies_are_disclosed_and_covered(tmp_path, gated):
    _native()
    result = _prove(tmp_path, _bus(tmp_path, gated=gated, helpers=BUS_HELPERS))
    row = result["row"]
    assert row["status"] == "PASS", result
    assert row["flop_lemma_proof"]["status"] == "PASS" and row["flop_lemma_proof"]["helper_assertions"] > 0, row
    assert row["checked_signals"] == 3, row
    assert row["delayed_response_cover"]["status"] == "PASS", row
    assert any(item.startswith("delayed_response_channels: rvalid") and "bus.md" in item
               for item in row["assumptions"]), row
    assert "asserted, none assumed" in result["detail"]


def test_native_wrong_helper_is_refuted_and_never_believed(tmp_path):
    _native()
    wrong = {**BUS_HELPERS, "invariants": [{"holds": "!asking"}]}
    row = _prove(tmp_path, _bus(tmp_path, late_tag=True, helpers=wrong))["row"]
    assert row["flop_lemma_proof"]["status"] != "PASS", row
    assert row["status"] == "FAIL" and row["unknown_after_reset"] == ["q"], row


@pytest.mark.parametrize("text", [
    "1); assume (0", "asking) || (1", "$anyconst", "other", "known(owed)", "known(1)", "`define", "", "asking; 1"])
def test_helper_expression_stays_one_assertion_condition(text):
    from formal_x_after_reset import helper_expression

    names = {"asking": ("d", "x"), "owed": ("vibeic_pending_0", None)}
    with pytest.raises(ValueError):
        helper_expression(text, names)
    assert helper_expression("!known(asking) || owed[0] == 1'b1", names) == "! (x == 0) || vibeic_pending_0 [ 0 ] == 1'b1"


def test_reply_after_drained_reset_is_not_cross_reset(tmp_path):
    """A reply in reset drains the first grant. The next reply is fresh."""
    import subprocess
    from formal_x_after_reset import wrapper

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("requires Icarus Verilog")
    text, _ = wrapper("dut", [("rst", 1), ("clk", 1), ("gnt", 1), ("reply", 1)],
                      [("req", 1)], {"rst": 1}, 1, ("clk", "posedge"),
                      channels=[("req", "gnt", "reply", "rst")])
    monitor = text[text.index("  reg [2:0] vibeic_pending_0"):].split("    response_has_grant_0:")[0]
    condition = text.split("reply_owed_across_reset_0: cover (")[1].split(");")[0]
    bench = """
module tb;
  reg clk=0, vibeic_xr_reset_0=0, gnt=0, reply=0;
  wire vibeic_xr_released=1, vibeic_xr_x_0=0, vibeic_xr_d_0=1;
""" + monitor + """
  end
  wire hit = """ + condition + """;
  task tick(input [2:0] signals);
    begin {vibeic_xr_reset_0,gnt,reply}=signals; #1 clk=1; #1 clk=0; end
  endtask
  initial begin
    tick(3'b010); tick(3'b101); tick(3'b010);
    reply=1; gnt=0; #1;
    if (hit !== 0) $fatal(1, "fresh response counted as owed");
    tick(3'b001); tick(3'b010); tick(3'b100);
    vibeic_xr_reset_0=0; reply=1; #1;
    if (hit !== 1) $fatal(1, "surviving response missed");
  end
endmodule
"""
    (tmp_path / "tb.sv").write_text(bench)
    subprocess.run(["iverilog", "-g2012", "tb.sv"], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "a.out"], cwd=tmp_path, check=True)
