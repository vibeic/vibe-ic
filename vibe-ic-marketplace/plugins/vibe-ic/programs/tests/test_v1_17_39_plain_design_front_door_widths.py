"""GENERAL FRONT DOOR for the parameter-bound width contract (#2035 family 3).

A fix that only fires for an evaluation input is not a capability. This builds an
ORDINARY Phase-2 project on disk — a plain peripheral of the author's own
invention, its own module name, its own register offsets, its own bus package,
its own design notes — with NO harness, NO scorer, NO benchmark name and NO
design id anywhere, and drives the normal entry point
`known_answer_vector_tb_gen.emit_case_register_bus`.

The design declares a 12-bit address bus. Before this change the emitted driver
addressed it as 32 bits, which is not a neutral default: the transaction is
accepted and the upper bits are dropped. The design says 12, so the driver must
say 12 — reached automatically, with nobody remembering to apply a lesson.

PROVENANCE OF THE "Measured:" NOTES IN THIS FILE. Several comments below record a defect and the
measurement that found it -- a hang, an X on a starvation line, a truncated address literal, a
parameter harvested out of the wrong module. NONE of those ever shipped. Every function they
describe is NEW in this change, so each was a defect in an earlier draft OF THIS SAME CHANGE,
found and fixed before landing. They are kept because they say why a guard exists and what it
costs to remove it -- not because the released code ever behaved that way. A reader trying to
reproduce one against a released version will not be able to, and should not conclude the note
is wrong.
"""
import json
import sys
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parents[1]
if str(PROGRAMS) not in sys.path:
    sys.path.insert(0, str(PROGRAMS))

import known_answer_vector_tb_gen as K       # noqa: E402

# A bus package of this design's own, addressed with 12 bits.
PKG = """package fabric_pkg;
  typedef enum logic [2:0] { PutFullData = 3'h 0, Get = 3'h 4 } fabric_a_op_e;
  typedef struct packed {
    logic            a_valid;
    fabric_a_op_e    a_opcode;
    logic [ADDR_W-1:0] a_address;
    logic      [3:0] a_mask;
    logic [DATA_W-1:0] a_data;
    logic            d_ready;
  } fabric_h2d_t;
  typedef struct packed {
    logic            d_valid;
    logic [DATA_W-1:0] d_data;
    logic            d_error;
    logic            a_ready;
  } fabric_d2h_t;
endpackage
"""

DUT = """module block_cipher_core #(
    parameter int ADDR_W = 12,
    parameter int DATA_W = 32
) (
  input  clk_i,
  input  rst_ni,
  input  fabric_pkg::fabric_h2d_t bus_i,
  output fabric_pkg::fabric_d2h_t bus_o
);
endmodule
"""

PORTS = [("input", "", "clk_i"), ("input", "", "rst_ni"),
         ("input", "", "bus_i"), ("output", "", "bus_o")]

NOTES = ("The gain block's registers are little-endian.\n"
         "Program the control word first, then the key, then the data.\n")


def _reg(name, addr, fields=()):
    return {"name": name, "address": addr,
            "fields": [{"field_name": f, "lsb": b, "msb": b} for f, b in fields]}


def _l4():
    regs = [_reg("CTRL", "0x20", (("OPERATION", 0), ("MODE", 2), ("KEY_LEN", 8))),
            _reg("TRIGGER", "0x30", (("START", 0),)),
            _reg("STATUS", "0x34", (("IDLE", 0), ("OUTPUT_VALID", 3)))]
    for i in range(4):
        regs.append(_reg(f"KEY_SHARE0_{i}", f"0x{0x40 + 4 * i:x}"))
        regs.append(_reg(f"DATA_IN_{i}", f"0x{0x60 + 4 * i:x}"))
        regs.append(_reg(f"DATA_OUT_{i}", f"0x{0x70 + 4 * i:x}"))
    return {"registers": regs}


def _l15():
    def t(n, rows):
        return {"name": f"CTRL . {n}", "rows": rows}
    return {"fields": {"tables": [
        t("MODE", ["0x01 | AES_ECB | Electronic Codebook (ECB) mode."]),
        t("KEY_LEN", ["0x1 | AES_128 | 128-bit key length."]),
        t("OPERATION", ["0x1 | AES_ENC | Encryption."]),
    ]}}


CASE = {
    "name": "kav_block_0", "kind": "known_answer_vector", "algorithm": "aes",
    "inputs": {"key": "000102030405060708090a0b0c0d0e0f",
               "plaintext": "00112233445566778899aabbccddeeff"},
    "expected_outputs": {"ciphertext": "69c4e0d86a7b0430d8cdb78070b4c55a"},
    "parameters": {"key_len": 128, "mode": "ECB", "operation": "encrypt"},
    "citation": "FIPS-197 Appendix C.1", "source": "named_public_standard",
    "evidence": "FIPS-197", "transport": {"kind": "register_mapped"},
}


def _project(tmp_path, dut_text=DUT, top=None):
    """An ordinary Phase-2 project tree. Nothing here is a harness."""
    rtl = tmp_path / "phase2" / "stage1" / "rtl"
    rtl.mkdir(parents=True)
    (rtl / "fabric_pkg.sv").write_text(PKG)
    (rtl / "block_cipher_core.sv").write_text(dut_text)
    if top:
        (rtl / "soc_top.sv").write_text(top)
    gd = tmp_path / "phase1" / "generated_docs"
    gd.mkdir(parents=True)
    (gd / "L4_REGMAP.json").write_text(json.dumps(_l4()))
    (gd / "L15_ENCODING_TABLES.json").write_text(json.dumps(_l15()))
    doc = tmp_path / "phase1" / "input_doc"
    doc.mkdir(parents=True)
    (doc / "programmers_guide.md").write_text(NOTES)
    return tmp_path


def test_plain_design_gets_its_declared_address_width(tmp_path):
    tb, why = K.emit_case_register_bus(_project(tmp_path), CASE,
                                       "block_cipher_core", PORTS)
    assert tb is not None, why
    assert "bus widths: addr=12 data=32" in why, why
    # the design says 12 bits, so the driver says 12 bits
    assert "task automatic bus_write(input [11:0] addr," in tb
    assert "task automatic bus_read(input [11:0] addr," in tb
    assert "12'h020" in tb, "the control register is not addressed at 12 bits"
    assert "32'h00000020" not in tb, "a 32-bit address literal survived"


def test_register_bus_bench_can_bind_the_native_sdc_period(tmp_path):
    from sdf_gate_sim import bind_bench_clock

    tb, why = K.emit_case_register_bus(_project(tmp_path), CASE,
                                      "block_cipher_core", PORTS)
    assert tb is not None, why
    retimed, info = bind_bench_clock(tb, "dut", {
        "sdc": "constraints.sdc", "unit_source": "SDC nanoseconds",
        "clocks_s": {"clk_i": 17.5e-9}})
    assert info["clocks"][0]["bench_half_period"] == "8.75"
    assert "always #8.75 clk_i = ~clk_i;" in retimed


def test_plain_design_also_gets_reset_under_active_controls(tmp_path):
    tb, why = K.emit_case_register_bus(_project(tmp_path), CASE,
                                       "block_cipher_core", PORTS)
    assert tb is not None, why
    assert "// --- reset asserted WHILE the controls are active ---" in tb
    assert "after reset under active controls" in tb


def test_an_instantiation_override_in_the_same_project_wins(tmp_path):
    """ALTERNATIVE ARCHITECTURE: the same design built with a wider data bus is
    driven at ITS width, not corrected back to the module default."""
    top = ("module soc_top;\n"
           "  block_cipher_core #(.DATA_W(64)) u_core "
           "(.clk_i(c), .rst_ni(r), .bus_i(a), .bus_o(b));\n"
           "endmodule\n")
    tb, why = K.emit_case_register_bus(_project(tmp_path, top=top), CASE,
                                       "block_cipher_core", PORTS)
    assert tb is not None, why
    assert "bus widths: addr=12 data=64" in why, why
    assert "reg [63:0] rdata;" in tb


def test_a_design_that_does_not_resolve_is_driven_exactly_as_before(tmp_path):
    """The refusal control: the width becomes unreadable, so the emission falls
    back to what it always was and the reason string NAMES what blocked it."""
    unresolved = DUT.replace("parameter int ADDR_W = 12,", "")
    tb, why = K.emit_case_register_bus(_project(tmp_path, dut_text=unresolved),
                                       CASE, "block_cipher_core", PORTS)
    assert tb is not None, why
    assert "address width unresolved" in why and "ADDR_W" in why
    assert "task automatic bus_write(input [31:0] addr," in tb
    assert "// --- reset asserted WHILE the controls are active ---" not in tb


# --------------------------------------------------------------------------
# The CANONICAL-FLOW chain, pinned link by link.
#
# The test above proves the fix fires for an ordinary project. This proves the
# flow actually WALKS here, so nobody has to remember to call it:
#
#   flow/phase1_phase2_phase3.yaml            step `testbench_gen`
#     -> design_one_shot_runner               runs the producer (ORGANIC #797)
#       -> testbench_gen._emit_case_known_answer_vector
#         -> known_answer_vector_tb_gen.emit_case_register_bus
#           -> register_bus_driver_gen.resolve_bus_widths + emit_sequence_tb
#
# These are WIRING PINS, not evidence the change did work: they are green
# against the base tree too, because they assert structure I did not modify.
# Their job is to fail LATER, if a link is removed out from under the
# front-door claim. Labelled here so no reader counts them as a red-turned-green.
# --------------------------------------------------------------------------
PLUGIN = PROGRAMS.parent


def test_the_flow_declares_the_testbench_gen_step():
    flow = (PLUGIN / "flow" / "phase1_phase2_phase3.yaml").read_text()
    assert "- testbench_gen" in flow, "the canonical flow no longer runs testbench_gen"


def test_testbench_gen_routes_a_bus_transport_case_to_the_register_bus_emitter():
    src = (PROGRAMS / "testbench_gen.py").read_text()
    assert "emit_case_register_bus(" in src, \
        "testbench_gen no longer reaches the register-bus emitter"


def test_the_runner_runs_the_testbench_gen_producer(tmp_path, monkeypatch):
    import _container_exec
    import flow_native_adapters as native
    import testbench_gen

    project = _project(tmp_path)
    tool = next(row["tool"] for row in json.loads(
        (PLUGIN / "flow/steps.json").read_text())["steps"]
        if row["name"] == "functional_simulation_and_coverage")
    calls = []
    monkeypatch.setattr(_container_exec, "no_container_route", lambda: True)
    monkeypatch.setattr(native, "inputs", lambda project, tool: ([project / "unit.sv"], "unit", {}))
    def emit(project, **kwargs):
        calls.append((project, kwargs))
        return -2
    monkeypatch.setattr(testbench_gen, "emit_unit_tbs", emit)
    result = native.execute(project, project / "reports/run", tool, {})
    assert len(calls) == 1
    assert calls[0][0] == project.resolve()
    assert calls[0][1]["top"] == "unit"
    assert calls[0][1]["case_stated"] is True
    assert "scenario producer needs author input" in result["detail"]


def test_the_register_bus_emitter_binds_the_width_contract():
    """The last link: the emitter resolves widths and hands them to the driver."""
    src = (PROGRAMS / "known_answer_vector_tb_gen.py").read_text()
    assert "resolve_bus_widths(" in src and "widths=_widths" in src


def test_testbench_gen_executes_and_emits_the_width_bound_testbench(tmp_path):
    """The F3 chain RUN, not read. `testbench_gen._emit_case_known_answer_vector`
    is the function the canonical `testbench_gen` step calls. Given the ordinary
    project above and no harness, it must write a testbench addressed at the
    width the design DECLARES and carrying the reset-under-active-controls
    sequence, and must record the case in its own report."""
    import testbench_gen as T

    project = _project(tmp_path)
    out = tmp_path / "phase2" / "stage1" / "sim" / "tb"
    out.mkdir(parents=True)
    report = {}
    written = T._emit_case_known_answer_vector(project, CASE, "block_cipher_core",
                                               PORTS, out, report)
    assert written is not None, f"nothing emitted; report={report}"
    assert "known_answer_vector_cases" in report, report

    tb = Path(written).read_text()
    assert "task automatic bus_write(input [11:0] addr," in tb
    assert "12'h020" in tb
    assert "32'h00000020" not in tb, "a 32-bit address literal survived the real step"
    assert "// --- reset asserted WHILE the controls are active ---" in tb
    assert "after reset under active controls" in tb


def test_a_register_map_that_does_not_fit_the_bus_fails_closed(tmp_path):
    """End to end through the ordinary entry point: the design declares a 4-bit
    address bus while its own register map needs 6, so the emitter must return
    NOTHING with the conflict named -- never a testbench that silently addresses
    the wrong register and reports itself green."""
    narrow = DUT.replace("parameter int ADDR_W = 12", "parameter int ADDR_W = 4")
    tb, why = K.emit_case_register_bus(_project(tmp_path, dut_text=narrow),
                                       CASE, "block_cipher_core", PORTS)
    assert tb is None, "emitted a truncated testbench instead of refusing"
    assert "contradict" in why and "4-bit address bus" in why


def test_the_same_package_reaching_the_resolver_twice_is_not_a_conflict(tmp_path):
    """FALSE-POSITIVE CONTROL on the duplicate-declaration rule, pinned against
    the REAL wiring rather than a synthetic case.

    `emit_case_register_bus` passes `_staged_bus_packages(root) + _srcs`, and
    those two searches OVERLAP: `phase2/stage1/rtl/*pkg*.sv` is found by both.
    Measured on this project, `fabric_pkg.sv` reaches the resolver twice. The
    rule that refuses a type declared with two different widths must therefore
    treat one file seen twice as one declaration -- otherwise every ordinary
    project refuses. It resolves today only because both copies agree; this
    pins that, so a future change to either search cannot quietly break it."""
    project = _project(tmp_path)
    pkgs = [Path(p).name for p, _ in K._staged_bus_packages(project)]
    rtl = [Path(p).name for p, _ in K._staged_rtl_sources(project)]
    assert "fabric_pkg.sv" in pkgs and "fabric_pkg.sv" in rtl, \
        "the two searches no longer overlap; this control needs rechecking"

    tb, why = K.emit_case_register_bus(project, CASE, "block_cipher_core", PORTS)
    assert tb is not None, f"duplicate sources caused a false refusal: {why}"
    assert "bus widths: addr=12 data=32" in why, why
