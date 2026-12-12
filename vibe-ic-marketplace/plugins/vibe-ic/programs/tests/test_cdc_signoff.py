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


@pytest.mark.parametrize("sta_path", [
    "steps/final_electrical_analysis/openroad_stapostpnr",
    "steps/post_route_timing_repair/openroad_stapostpnr",
    "runs/native/sta",
    "runs/native/sta_with_flow_copy",
])
def test_crosscheck_reads_the_native_sta_view(tmp_path, monkeypatch, sta_path):
    import subprocess
    import librelane_contract

    folder = tmp_path / sta_path
    (folder / "slow").mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({
        "meta": {"step": "OpenROAD.STAPostPNR"}, "STA_CORNERS": ["slow"]}))
    (folder / "state_out.json").write_text(json.dumps({
        "metrics": {"timing__setup__ws__corner:slow": 2.0}}))
    (folder / "slow/sta.log").write_text("native timing report\n")
    if sta_path.endswith("_with_flow_copy"):
        copied = tmp_path / "steps/final_electrical_analysis/openroad_stapostpnr"
        (copied / "copy").mkdir(parents=True)
        (copied / "config.json").write_text(json.dumps({
            "meta": {"step": "OpenROAD.STAPostPNR"}, "STA_CORNERS": ["copy"]}))
        (copied / "state_out.json").write_text(json.dumps({
            "metrics": {"timing__setup__ws__corner:copy": 3.0}}))
        (copied / "copy/sta.log").write_text("copied timing report\n")
    monkeypatch.setattr(librelane_contract, "post_pnr_timing_inputs", lambda *args: {
        "liberties": [], "sta_netlist": "n.v", "sdc": "s.sdc", "spef": "s.spef"})

    class Commands:
        def run(self, argv):
            return subprocess.CompletedProcess(argv, 0, "VIBEIC_UNIT 1e-9\n", "")

    result = cdc_signoff.run(tmp_path, tmp_path, {}, [], {"DESIGN_NAME": "unit"}, Commands())
    assert result["status"] == "MEASURED"
    assert result["report"]["corner"] == "slow"
    assert result["metrics"]["sdc_structure_disagreements"] == 0


def test_crosscheck_classifies_with_the_sta_answers(tmp_path, monkeypatch):
    import subprocess
    import librelane_contract
    import path_spice_tool
    monkeypatch.setattr(path_spice_tool, "native_sta_folder", lambda project: tmp_path)
    monkeypatch.setattr(path_spice_tool, "worst_setup_corner", lambda folder: "max_ss")
    monkeypatch.setattr(librelane_contract, "post_pnr_timing_inputs", lambda *a: {
        "liberties": [], "sta_netlist": "n.v", "sdc": "s.sdc", "spef": "s.spef"})
    crossing = {"crossings": [{"source_cell": "$flatten\\_1_.$auto$ff", "destination_cell": "\\_2_.IQ",
                               "synchronised": False}],
                "synchronisers": [{"source_cell": "\\_3_.IQ", "source_q_index": 0, "source_label": "req",
                                   "from_domain": "clk_a", "to_domain": "clk_b", "stage1_cell": "\\_4_.IQ",
                                   "stage1_d_index": 0, "stage1_label": "m", "stage2_cells": ["\\_5_.IQ"],
                                   "stage2_labels": ["q"]}]}
    findings = [{"rule": "CDC_REG_NO_SYNC", "severity": "ERROR", "message": "",
                 "evidence": {"cell": "$flatten\\_1_.$auto$ff", "register": "bad",
                              "from_domain": "clk_a", "to_domain": "clk_b"}}]

    def answers(source_to_stage1, unsync):
        class Commands:
            def run(self, argv):
                text = Path(argv[-1]).read_text()
                assert "{_1_}" in text and "{_4_}" in text and "set_propagated_clock" in text
                return subprocess.CompletedProcess(argv, 0, (
                    "VIBEIC_UNIT 1e-9\nVIBEIC_CLOCK clk_a 20.0 clk_a\nVIBEIC_CLOCK clk_b 27.0 clk_b\n"
                    f"VIBEIC_PATH x0 {unsync}\nVIBEIC_PATH x1 {source_to_stage1}\n"
                    "VIBEIC_PATH x2 TIMED 25.1 clk_b clk_b\nVIBEIC_CELLS x2 _4_ DFF _5_ DFF\n"), "")
        return Commands()
    asynchronous = cdc_signoff.run(tmp_path, tmp_path, crossing, findings, {"DESIGN_NAME": "t"},
                                   answers("UNTIMED", "UNTIMED"))
    assert [d["rule"] for d in asynchronous["report"]["disagreements"]] == ["CDC_UNSYNC_UNTIMED"]
    assert asynchronous["explained"] == []
    synchronous = cdc_signoff.run(tmp_path, tmp_path, crossing, findings, {"DESIGN_NAME": "t"},
                                  answers("TIMED 3.0 clk_a clk_b", "TIMED 2.0 clk_a clk_b"))
    assert [d["rule"] for d in synchronous["report"]["disagreements"]] == ["CDC_SDC_TIMES_SYNCHRONISED"]
    assert synchronous["explained"] == ["bad"]
    row = synchronous["report"]["synchronisers"][0]
    assert row["status"] == "NOT_MEASURED"  # no Liberty here: never a defaulted tau


def test_crosscheck_uses_the_sta_folder_named_by_current_state(tmp_path, monkeypatch):
    import subprocess
    import librelane_contract
    from flow_native_adapters import Commands

    current = tmp_path / "steps/post_route_timing_repair/openroad_stapostpnr"
    older = tmp_path / "runs/earlier_sta"
    for folder, corner in ((current, "current"), (older, "earlier")):
        corner_dir = folder / corner
        corner_dir.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({
            "meta": {"step": "OpenROAD.STAPostPNR"}, "STA_CORNERS": [corner]}))
        (folder / "state_out.json").write_text(json.dumps({
            "metrics": {f"timing__setup__ws__corner:{corner}": 1.0}}))
        (corner_dir / "sta.log").write_text("native timing report\n")

    monkeypatch.setattr(librelane_contract, "post_pnr_timing_inputs", lambda *a: {
        "liberties": [], "sta_netlist": "n.v", "sdc": "s.sdc", "spef": "s.spef"})
    monkeypatch.setattr(Commands, "run", lambda self, argv:
                        subprocess.CompletedProcess(argv, 0, "VIBEIC_UNIT 1e-9\n", ""))
    state = {"sdf": {"current": str(current / "current/top.sdf")}}
    result = cdc_signoff.run(tmp_path, tmp_path, {}, [], {"DESIGN_NAME": "unit"},
                             Commands(tmp_path), state=state)
    assert result["status"] == "MEASURED"
    assert result["report"]["corner"] == "current"
