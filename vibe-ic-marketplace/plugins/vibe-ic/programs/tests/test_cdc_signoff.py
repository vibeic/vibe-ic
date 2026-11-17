"""Clock-domain crossing rules, the OpenSTA cross-check helpers and the MTBF arithmetic."""
import json
import math
import shutil
from pathlib import Path

import pytest

import _cdc_netlist as native
import cdc_signoff
from flow_native_adapters import execute

SYNC = ("module sync2(input clk,rst_n,d,output reg q); reg m; "
        "always @(posedge clk or negedge rst_n) if(!rst_n) begin m<=0; q<=0; end "
        "else begin m<=d; q<=m; end endmodule\n")


def run_cdc(tmp_path, body, ports="input clk_a,clk_b,rst_n,x,y,output reg o"):
    rtl = tmp_path / "unit.v"
    rtl.write_text(SYNC + f"module unit({ports}); {body} endmodule\n")
    result = execute(tmp_path, tmp_path / "native", {"adapter": "cdc", "rtl": [str(rtl)], "top": "unit"}, {})
    report = json.loads(next(Path(p) for p in result["reports"] if p.endswith("cdc.json")).read_text())
    return result, {f["rule"] for f in report["findings"]}, report


SOURCE = ("reg a0,a1; always @(posedge clk_a or negedge rst_n) if(!rst_n) begin a0<=0; a1<=0; end "
          "else begin a0<=x; a1<=y; end ")


@pytest.mark.parametrize("case,rules,unresolved", [
    ("synchronised", set(), 0),
    ("no_sync", {"CDC_REG_NO_SYNC"}, 1),
    ("logic_before_sync", {"CDC_REG_NO_SYNC"}, 2),
    ("reconvergence", {"CDC_RECONVERGENCE"}, 1),
    ("divergence", {"CDC_DIVERGENT_SYNC"}, 1),
])
def test_structural_crossing_rules(tmp_path, case, rules, unresolved):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    body = SOURCE + {
        "synchronised": "wire s0; sync2 u0(.clk(clk_b),.rst_n(rst_n),.d(a0),.q(s0)); "
                        "always @(posedge clk_b) o<=s0;",
        "no_sync": "always @(posedge clk_b) o<=a0;",
        "logic_before_sync": "wire s0; sync2 u0(.clk(clk_b),.rst_n(rst_n),.d(a0&a1),.q(s0)); "
                             "always @(posedge clk_b) o<=s0;",
        "reconvergence": "wire s0,s1; sync2 u0(.clk(clk_b),.rst_n(rst_n),.d(a0),.q(s0)); "
                         "sync2 u1(.clk(clk_b),.rst_n(rst_n),.d(a1),.q(s1)); always @(posedge clk_b) o<=s0&s1;",
        "divergence": "wire s0,s1; sync2 u0(.clk(clk_b),.rst_n(rst_n),.d(a0),.q(s0)); "
                      "sync2 u1(.clk(clk_b),.rst_n(rst_n),.d(a0),.q(s1)); always @(posedge clk_b) o<=s0^s1;",
    }[case]
    result, found, report = run_cdc(tmp_path, body)
    assert found == rules
    assert result["metrics"]["unresolved_crossings"] == unresolved
    if case == "synchronised":
        sync = report["crossings"]["synchronisers"]
        assert len(sync) == 1 and sync[0]["stage2_cells"]
    if case == "logic_before_sync":
        finding = next(f for f in report["findings"] if f["rule"] == "CDC_REG_NO_SYNC")
        assert "combinational logic before the first synchroniser flop" in finding["evidence"]["reasons"]


def test_multibit_crossing_is_a_proof_obligation_whatever_its_name(tmp_path):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    for name in ("ptr_gray", "ptr_bin"):
        body = (f"reg [2:0] {name}; always @(posedge clk_a) {name}<={name}+1; "
                f"wire [2:0] s; sync2 u0(.clk(clk_b),.rst_n(rst_n),.d({name}[0]),.q(s[0])); "
                f"sync2 u1(.clk(clk_b),.rst_n(rst_n),.d({name}[1]),.q(s[1])); "
                f"sync2 u2(.clk(clk_b),.rst_n(rst_n),.d({name}[2]),.q(s[2])); always @(posedge clk_b) o<=^s;")
        (tmp_path / name).mkdir()
        result, found, report = run_cdc(tmp_path / name, body)
        assert found == {"CDC_MULTIBIT_PROOF_REQUIRED"}
        assert result["metrics"]["unresolved_crossings"] == 0
        assert result["metrics"]["multibit_crossings_awaiting_proof"] == 1
        assert report["crossings"]["proof_obligations"][0]["width"] == 3


def test_single_clock_design_has_no_crossing_work(tmp_path):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    result, found, report = run_cdc(tmp_path, "always @(posedge clk_a) o<=x;")
    assert found == set() and result["metrics"] == {"unresolved_crossings": 0}
    assert report["crossings"]["synchronisers"] == []


@pytest.mark.parametrize("expr,values,expected", [
    ("D", {"D": 1}, 1), ("(!RN)", {"RN": 1}, 0), ("(SE*SI)+(!SE*D)", {"SE": 0, "SI": 1, "D": 0}, 0),
    ("(SE SI)+(SE' D)", {"SE": 1, "SI": 1, "D": 0}, 1), ("A^B", {"A": 1, "B": 1}, 0),
])
def test_liberty_boolean_functions(expr, values, expected):
    assert cdc_signoff.evaluate(expr, values) == expected


def test_instance_candidates_strip_the_flattened_cell():
    assert cdc_signoff.instance_candidates("$flatten\\_0451_.$auto$ff.cc:266$12") == ["_0451_"]
    assert cdc_signoff.instance_candidates("\\u_sync.meta_reg.IQ")[0] == "u_sync.meta_reg"


def test_mtbf_formula_in_log10_hours():
    value = cdc_signoff.log10_mtbf_hours(5e-9, 1e-10, 1e-10, 5e7, 5e7)
    expected = math.log10(math.exp(50) / (1e-10 * 5e7 * 5e7) / 3600)
    assert value == pytest.approx(expected)


def test_parse_sta_records():
    out = ("VIBEIC_UNIT 1e-09\nVIBEIC_CLOCK clk_a 20.0 clk_a\nVIBEIC_CLOCK clk_b 27.0 clk_b\n"
           "VIBEIC_PATH x0 UNTIMED\nVIBEIC_PATH x1 TIMED 18.5 clk_b clk_b\n"
           "VIBEIC_CELLS x1 _12_ gf180mcu_fd_sc_mcu7t5v0__dffrnq_1 _13_ gf180mcu_fd_sc_mcu7t5v0__dffrnq_1\n")
    parsed = cdc_signoff.parse_sta(out)
    assert parsed["clocks"]["clk_b"]["period"] == 27.0
    assert parsed["paths"]["x0"]["kind"] == "UNTIMED" and parsed["paths"]["x1"]["slack"] == 18.5
    assert parsed["cells"]["x1"]["source_ref"].endswith("dffrnq_1")


def test_lifetime_from_documents(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "signoff_requirements.md").write_text(
        "# Signoff\n\n- Lifetime: electromigration lifetime T0.1 of at least 100,000 hours at 85 C.\n")
    hours, record = cdc_signoff.lifetime_hours(tmp_path)
    assert hours == 100000.0
    (docs / "signoff_requirements.md").write_text("# Signoff\n\n- Lifetime: not declared.\n")
    assert cdc_signoff.lifetime_hours(tmp_path)[0] is None
