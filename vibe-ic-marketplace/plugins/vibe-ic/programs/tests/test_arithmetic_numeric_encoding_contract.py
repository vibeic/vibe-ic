"""Neutral typed arithmetic representation contract and real oracle controls."""
import json
import shutil
import subprocess

import pytest
import arith_oracle_tb_gen as oracle
import professional_tb_gen as professional
import formal_serial_reference as formal

IC_CLASS = "digital_arithmetic_primitive"
ABSENT = object()


def project(tmp_path, *, source=ABSENT, generated=ABSENT,
            port_signed=ABSENT, serial=False, modulus=None, result_width=8):
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    data = [{"name": "a", "direction": "input", "width": 4},
            {"name": "b", "direction": "input", "width": 1 if serial else 4},
            {"name": "r", "direction": "output", "width": 1 if serial else result_width}]
    if port_signed is not ABSENT:
        for p in data[:2]:
            p["signed"] = port_signed
    if serial:
        data += [{"name": "clk", "direction": "input", "width": 1},
                 {"name": "rst", "direction": "input", "width": 1}]
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps(
        {"top_module": "arithmetic_unit", "top_ports": data}))
    function = {"result": "r", "operands": ["a", "b"],
                "operator": "*" if serial else "+",
                "modulus_bits": modulus if modulus is not None else (4 if serial else result_width)}
    source_doc = {"function": function}
    if source is not ABSENT:
        source_doc["integer_encoding"] = source
    (tmp_path / "declaration.json").write_text(json.dumps(source_doc))
    plugin = tmp_path / "plugin_output"
    plugin.mkdir()
    generated_doc = {"function": function}
    if generated is not ABSENT:
        generated_doc["integer_encoding"] = generated
    if serial:
        generated_doc.update(bit_order="LSB_first", latency_cycles=2,
                             reset_polarity="active_high", size_param=4)
    (plugin / "declaration.json").write_text(json.dumps(generated_doc))
    return tmp_path


@pytest.mark.parametrize("source,generated,sign", [
    ("unsigned", "signed_2c", ABSENT),
    ("signed_2c", "unsigned", ABSENT),
    ("sign_magnitude", "signed", True),
    ("ones_complement", ABSENT, True),
    ("fixed_q2_2", ABSENT, True),
    (None, "unsigned", False),
    (ABSENT, "sign_magnitude", True),
    ("unsigned", None, False),
    ("unsigned", {"format": "unsigned"}, False),
])
def test_parallel_explicit_conflict_or_unknown_defers(tmp_path, source, generated, sign):
    p = project(tmp_path, source=source, generated=generated, port_signed=sign)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is None and "encoding" in why, (spec, why)
    report, code = oracle.generate(p, IC_CLASS)
    assert code == 2 and report["verdict"] == "DEFER", report
    shape, why = professional.classify_dut(p, IC_CLASS)
    assert shape["kind"] == "generic" and "encoding" in shape["reference_refusal"]


@pytest.mark.parametrize("source,generated,sign,expected", [
    ("unsigned", ABSENT, ABSENT, False),
    ("signed_2c", "signed", ABSENT, True),
    ("unsigned", " UNSIGNED ", False, False),
    (ABSENT, "signed", ABSENT, True),
    (ABSENT, ABSENT, True, True),
    (ABSENT, ABSENT, False, False),
])
def test_supported_and_legacy_unambiguous_encoding_preserved(tmp_path, source, generated, sign, expected):
    p = project(tmp_path, source=source, generated=generated, port_signed=sign)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is not None and spec["signed"] is expected, why
    assert oracle.parallel_golden(spec, 15, 1) == (0 if expected else 16)
    shape, why = professional.classify_dut(p, IC_CLASS)
    assert shape["kind"] == "parallel_arith" and shape["spec"]["signed"] is expected


def test_no_encoding_or_operand_signedness_remains_unresolved(tmp_path):
    p = project(tmp_path)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is None and "undeclared" in why


def test_modular_overflow_only_matches_explicit_result_width(tmp_path):
    p = project(tmp_path, source="unsigned", result_width=4)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is not None, why
    assert oracle.parallel_golden(spec, 15, 1) == 0
    p = project(tmp_path / "wrong", source="unsigned", result_width=4, modulus=5)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is None and "modulus_bits" in why


@pytest.mark.parametrize("source,generated", [
    ("unsigned", "signed_2c"), ("sign_magnitude", "unsigned"),
    (ABSENT, "fixed_q2_2"),
])
def test_serial_and_professional_and_formal_owner_defer(tmp_path, source, generated):
    p = project(tmp_path, source=source, generated=generated, serial=True)
    spec, why = oracle.extract_serial_arith_spec(p, IC_CLASS)
    assert spec is None and "encoding" in why, (spec, why)
    assert oracle.read_declared_conventions(p, []) is None
    shape, why = professional.classify_dut(p, IC_CLASS)
    assert shape["kind"] == "generic", shape
    spec, why = formal.admit(p, IC_CLASS)
    assert spec is None and "encoding" in why
    request = {}
    case = {"name": "neutral_boundaries", "stimulus": "Exercise operand boundaries"}
    assert oracle.arithmetic_scenario_plan(p, IC_CLASS, case, request=request) is None
    assert request["verdict"] == "NOT_MEASURED"
    assert "encoding" in request["unsupported_requirements"][0]


def test_scenario_source_only_encoding_preserves_remaining_requirements(tmp_path):
    p = project(tmp_path, source="signed_2c", serial=True)
    request = {}
    case = {"name": "neutral_boundaries", "stimulus": "Exercise operand boundaries"}
    assert oracle.arithmetic_scenario_plan(p, IC_CLASS, case, request=request) is None
    assert request["verdict"] == "NOT_MEASURED"
    assert request["unsupported_requirements"] == []
    assert set(request["required_choices"]) == {
        "transaction_rearm", "rearm_reset_cycles", "parallel_hold"}


def test_serial_compatible_signed_alias_is_preserved(tmp_path):
    p = project(tmp_path, source="signed_2c", generated="signed", serial=True)
    spec, why = oracle.extract_serial_arith_spec(p, IC_CLASS)
    assert spec is not None and spec["signed"] is True, why
    assert oracle.read_declared_conventions(p, [])["signed"] is True
    shape, why = professional.classify_dut(p, IC_CLASS)
    assert shape["kind"] == "serial_stream"


@pytest.mark.parametrize("encoding,actual_signed,result_width", [
    ("unsigned", False, 8), ("signed_2c", True, 8),
    ("unsigned", False, 4),
])
def test_native_widening_and_modulo_boundaries(tmp_path, encoding, actual_signed, result_width):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus not available")
    p = project(tmp_path, source=encoding, result_width=result_width)
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    assert spec is not None, why
    pairs = [(15, 1), (8, 8), (7, 7), (3, 2), (15, 15)]
    tb = p / "tb.v"
    tb.write_text(oracle._emit_tb(spec, pairs=pairs))
    dut = p / "dut.v"
    def simulate(signed, saturate=False):
        sign = " signed" if signed else ""
        op = "($unsigned(a) + $unsigned(b) > 15) ? 4'd15 : a+b" if saturate else "a+b"
        # The saturation mutant computes with explicit widening, not an
        # expression whose width could itself truncate before the comparison.
        if saturate:
            op = "(({1'b0,a} + {1'b0,b}) > 5'd15) ? 4'd15 : a+b"
        dut.write_text(f"module arithmetic_unit(input{sign} [3:0] a,b,"
                       f" output{sign} [{result_width-1}:0] r); assign r={op}; endmodule\n")
        image = p / "sim.out"
        subprocess.run(["iverilog", "-g2012", "-o", str(image), str(dut), str(tb)], check=True,
                       capture_output=True, text=True)
        return subprocess.run(["vvp", str(image)], check=True, capture_output=True, text=True).stdout
    output = simulate(actual_signed)
    assert "ORACLE_TB_DONE pass=5/5" in output
    output = simulate(not actual_signed) if result_width > 4 else simulate(False, saturate=True)
    assert "ORACLE_TB_DONE pass=5/5" not in output and " FAIL " in output


def test_native_conflict_cannot_emit_wrong_widening_oracle(tmp_path):
    """Old admission creates an actual false-failure on valid unsigned RTL."""
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("native Icarus not available")
    p = project(tmp_path, source="unsigned", generated="signed_2c")
    spec, why = oracle.extract_arith_spec(p, IC_CLASS)
    transcript = ""
    if spec is not None:
        tb = p / "tb.v"
        tb.write_text(oracle._emit_tb(spec, pairs=[(15, 1), (8, 8)]))
        dut = p / "dut.v"
        dut.write_text("module arithmetic_unit(input [3:0] a,b, output [7:0] r);"
                       " assign r=a+b; endmodule\n")
        image = p / "sim.out"
        subprocess.run(["iverilog", "-g2012", "-o", str(image), str(dut), str(tb)],
                       check=True, capture_output=True, text=True)
        transcript = subprocess.run(["vvp", str(image)], check=True,
                                    capture_output=True, text=True).stdout
    assert spec is None and "encoding conflict" in why, (
        "incorrect oracle admitted for correct source unsigned DUT", transcript)
