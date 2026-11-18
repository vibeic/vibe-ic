"""SSO: the worst supply-pad group from the netlist, a deck on the IO library cells, nothing defaulted."""
import json

import sso_bounce as S

NETLIST = """
module chip (clk, o0, o1, o2);
 gf180mcu_fd_io__bi_24t u_o0 (.A(d0), .CS(t0), .DVDD(VDD), .DVSS(VSS), .IE(t0), .OE(t1), .PAD(o0), .PD(t0), .PU(t0), .SL(t0), .VDD(VDD), .VSS(VSS), .Y());
 gf180mcu_fd_io__bi_24t u_o1 (.A(d1), .CS(t0), .DVDD(VDD), .DVSS(VSS), .IE(t0), .OE(t1), .PAD(o1), .PD(t0), .PU(t0), .SL(t0), .VDD(VDD), .VSS(VSS), .Y());
 gf180mcu_fd_io__bi_24t u_o2 (.A(d2), .CS(t0), .DVDD(VDD), .DVSS(VSS), .IE(t0), .OE(t1), .PAD(o2), .PD(t0), .PU(t0), .SL(sl), .VDD(VDD), .VSS(VSS), .Y());
 gf180mcu_fd_io__in_c u_clk (.DVDD(VDD), .DVSS(VSS), .PAD(clk), .VDD(VDD), .VSS(VSS), .Y(c));
 gf180mcu_fd_io__dvdd u_p (.DVDD(VDD), .DVSS(VSS), .VDD(VDD), .VSS(VSS));
 gf180mcu_fd_io__dvss u_g (.DVDD(VDD), .DVSS(VSS), .VDD(VDD), .VSS(VSS));
 gf180mcu_fd_sc_mcu7t5v0__tiel tie0 (.ZN(t0), .VDD(VDD), .VSS(VSS));
 gf180mcu_fd_sc_mcu7t5v0__tieh tie1 (.Z(t1), .VDD(VDD), .VSS(VSS));
endmodule
"""
CONFIG = {"PDK": "gf180mcuD", "PAD_PLACE_IO_TERMINALS": [
    "gf180mcu_fd_io__bi_24t/PAD", "gf180mcu_fd_io__in_c/PAD", "gf180mcu_fd_io__dvdd/DVDD", "gf180mcu_fd_io__dvss/DVSS"]}
DECLARED = {"name": "TEST FIXTURE", "supply_pad_rlc": {"r_ohm": 0.2, "l_h": 5e-9, "c_f": 1e-12},
            "output_load_f": 20e-12, "corner": "typical", "voltage_v": 5.0, "temperature_c": 25,
            "input_edge_s": 1e-9}
PINS = "A CS DVDD DVSS IE OE PAD PD PU SL VDD VSS Y".split()


def _group():
    facts = S.io_facts("gf180mcuD")
    rows = S.instances(NETLIST)
    from bond_pad_map import terminal_map
    return facts, rows, S.groups(rows, facts, terminal_map(CONFIG))


def test_output_cells_and_supply_pads_are_grouped_by_their_shared_supply_nets():
    _, _, found = _group()
    assert len(found) == 1
    group = found[0]
    assert [o["pad_net"] for o in group["outputs"]] == ["o0", "o1", "o2"]
    assert group["power_pads"] == ["u_p"] and group["ground_pads"] == ["u_g"]


def test_deck_switches_all_but_one_output_on_the_library_cells_and_ties_controls(tmp_path):
    facts, rows, found = _group()
    group = found[0]
    for out in group["outputs"]:
        out["subckt"] = (PINS, "io.spice")
    value = S.constants(rows, {"VDD"}, {"VSS"})
    assert value["t0"] == 0 and value["t1"] == 1
    text = S.deck(group, facts, DECLARED, value, "io.spice", "models.sp", 2)
    assert ".option wnflag=1" in text and ".option method=gear" in text and '.include "models.sp"' in text and "lg ng die_g 5e-09" in text
    assert "x0 a_sw die_g die_p die_g die_g die_p pad_0 die_g die_g die_g die_p die_g open_0_Y" in text
    assert "x2 die_g die_g die_p die_g die_g die_p pad_q die_g die_g die_g die_p die_g open_2_Y" in text
    assert "cl2 pad_q 0 2e-11" in text and "meas tran vqmax max v(pad_q)" in text


def test_an_unresolved_slew_pin_takes_the_libraries_fast_setting():
    facts, rows, found = _group()
    group = found[0]
    for out in group["outputs"]:
        out["subckt"] = (["SL", "A", "PAD"], "io.spice")
    text = S.deck(group, facts, DECLARED, S.constants(rows, {"VDD"}, {"VSS"}), "a", "b", 2)
    assert "x2 die_g die_g pad_q" in text


def test_nothing_is_defaulted_without_a_full_declaration(tmp_path):
    report = S.execute(tmp_path, {"name": "x", "supply_pad_rlc": {"r_ohm": 1}}, netlist=None,
                       config=CONFIG, pdk_root="", directory=tmp_path)
    assert report["status"] == "NOT_MEASURED"
    assert "supply_pad_rlc.l_h" in report["reason"] and "output_load_f" in report["reason"]


def test_a_single_output_group_has_nothing_switching_with_it(tmp_path):
    netlist = tmp_path / "n.v"
    netlist.write_text("\n".join(line for line in NETLIST.splitlines() if "u_o1" not in line and "u_o2" not in line))
    report = S.execute(tmp_path, DECLARED, netlist=netlist, config=CONFIG, pdk_root="", directory=tmp_path)
    assert report["status"] == "NOT_APPLICABLE"


def test_step_91_reports_only_sso_when_only_sso_is_declared(tmp_path):
    import flow109_package_electrical as E
    path = tmp_path / E.BOUNDS
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"sso": {"name": "x"}}))
    report = E.execute(tmp_path, {"config": CONFIG, "directory": tmp_path / "sso"})
    assert report["component_status"] == "NOT_MEASURED" and "declaration incomplete" in report["detail"]


def test_an_aborted_deck_names_ngspice_s_own_abort_line(tmp_path, monkeypatch):
    import subprocess as sp
    import sso_bounce as SB
    log = ('Warning: diode_nd2ps_06v0: IKR too small\n'
           'doAnalyses: TRAN:  Timestep too small; time = 1.5e-08, timestep = 6.25e-23: '
           'trouble with node "e.x4.x3.ec_moscap#branch"\nrun simulation(s) aborted\n')
    monkeypatch.setattr(SB.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 1, log, ""))
    monkeypatch.setattr(SB, "deck", lambda *a, **k: "* deck\n")
    import path_spice_tool
    monkeypatch.setattr(path_spice_tool, "model_file", lambda *a, **k: {"path": "m.sp", "sections": []})
    monkeypatch.setattr(path_spice_tool, "device_names", lambda text: set())
    spice = tmp_path / "io.spice"; spice.write_text("")
    group = {"outputs": [{"subckt": ([], str(spice)), "pad_net": "q"}]}
    result = SB.simulate(group, {}, {"corner": "typical", "temperature_c": 25}, {}, tmp_path, tmp_path / "run", 0)
    assert "bounce_v" not in result
    assert result["abort"].startswith("doAnalyses: TRAN:  Timestep too small")
    assert "ec_moscap#branch" in result["abort"]


# Reviewer controls (cx-rev-6): each one published a wrong PASS or raised on 0220b3d1.
from pathlib import Path
from unittest.mock import patch
import subprocess

STEP = "package_and_external_load_electrical_models"
ABORT_LINE = ('doAnalyses: TRAN:  Timestep too small; time = 8.90762e-11, timestep = 6.25e-23: '
              'trouble with node "e.x4.x3.ec_moscap#branch"')
# ngspice-47's own output for a transient that stopped at 8 ns while the MAX window runs to 65 ns.
PARTIAL_WINDOW_LOG = """No. of Data Rows : 174

  Measurements for Transient Analysis

vq0                 =  0.00000e+00
vqmax               =  1.00000e-01 at=  7.00000e-09


Total analysis time (seconds) = 0.000479623
"""
COMPLETE_LOG = ("vq0 = 1.9e-09\nvqmax = 2.97e-01 at= 7.4e-09\ngroundmax = 4.7e-01 at= 7.1e-09\n"
                "supplymin = 4.89e+00 at= 6.9e-09\nvqend = 1.0e-03\n")


def _run(tmp_path, log=None, rc=0, declared=DECLARED, timeout=False, netlist_text=NETLIST):
    import path_spice_tool
    spice = tmp_path / "io.spice"
    spice.write_text(".end\n")
    netlist = tmp_path / "pads.v"
    netlist.write_text(netlist_text)

    def fake(*args, **kwargs):
        if timeout:
            raise subprocess.TimeoutExpired(args[0], 7200)
        return subprocess.CompletedProcess(args[0], rc, log, "")
    with patch.object(S, "_subckt_pins", return_value=(PINS, str(spice))), \
            patch.object(S.shutil, "which", return_value="/bin/ngspice"), \
            patch.object(S.subprocess, "run", side_effect=fake), \
            patch.object(path_spice_tool, "model_file", return_value={"path": "m.sp", "sections": []}), \
            patch.object(path_spice_tool, "device_names", return_value=set()):
        return S.execute(tmp_path, declared, netlist=netlist, config=CONFIG, pdk_root="", directory=tmp_path / "run")


def test_a_transient_that_stops_before_the_measurement_window_ends_has_no_number(tmp_path):
    report = _run(tmp_path, PARTIAL_WINDOW_LOG)
    assert report["status"] == "NOT_MEASURED" and "bounce_v" not in report
    assert "groundmax" in report["reason"] and "vqend" in report["reason"]


def test_an_abort_line_wins_over_exit_zero_and_present_measures(tmp_path):
    report = _run(tmp_path, COMPLETE_LOG + ABORT_LINE + "\nrun simulation(s) aborted\n", rc=0)
    assert report["status"] == "NOT_MEASURED" and "bounce_v" not in report
    assert ABORT_LINE in report["reason"]


def test_a_complete_transient_is_a_verdict_at_the_die_pad(tmp_path):
    report = _run(tmp_path, COMPLETE_LOG)
    assert report["status"] == "PASS" and report["bounce_v"] == round(0.297 - 1.9e-09, 6)
    assert "at the die pad" in report["reason"] and "VOH" in report["reason"]


def test_a_missing_quiet_peak_or_the_run_budget_is_not_measured(tmp_path):
    assert _run(tmp_path, "vq0 = 0\n")["status"] == "NOT_MEASURED"
    report = _run(tmp_path, timeout=True)
    assert report["status"] == "NOT_MEASURED" and "run budget 7200 s reached" in report["reason"]


def test_the_limit_applies_only_inside_its_stated_supply_range(tmp_path):
    report = _run(tmp_path, COMPLETE_LOG, declared={**DECLARED, "voltage_v": 3.3})
    assert report["status"] == "NOT_MEASURED" and "limit_v" not in report
    assert "3.3 V is outside the DVDD 4.5-5.5 V" in report["reason"]


def test_the_limit_applies_only_to_the_cells_its_document_states(tmp_path):
    text = NETLIST.replace("gf180mcu_fd_io__bi_24t", "gf180mcu_ef_io__bi_t")
    config = {**CONFIG, "PAD_PLACE_IO_TERMINALS": CONFIG["PAD_PLACE_IO_TERMINALS"] + ["gf180mcu_ef_io__bi_t/PAD"]}
    with patch.dict(CONFIG, config):
        report = _run(tmp_path, COMPLETE_LOG, netlist_text=text)
    assert report["status"] == "NOT_MEASURED" and "gf180mcu_ef_io__bi_t" in report["reason"]


def test_an_ill_typed_declaration_is_named_not_raised(tmp_path):
    import flow109_package_electrical as E
    path = tmp_path / E.BOUNDS
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"sso": {"supply_pad_rlc": [0.1]}}))
    report = E.execute(tmp_path, {"config": CONFIG, "directory": tmp_path / "sso"})
    assert report["component_status"] == "NOT_MEASURED" and "supply_pad_rlc (not an object)" in report["detail"]
    path.write_text(json.dumps({"sso": [1, 2]}))
    report = E.execute(tmp_path, {"config": CONFIG, "directory": tmp_path / "sso"})
    assert report["component_status"] == "NOT_MEASURED" and "sso (not an object)" in report["detail"]


def _selected(tmp_path, bounds, l1):
    import flow_engine as engine
    import flow109_package_electrical as E
    doc = tmp_path / "phase1/generated_docs/L1_DATASHEET.json"
    doc.parent.mkdir(parents=True)
    doc.write_text(json.dumps(l1))
    if bounds is not None:
        path = tmp_path / E.BOUNDS
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(bounds))
    table = engine.read_json(engine.TABLE)
    route = {"entry_step": STEP, "verify_through": STEP, "delivery_target": "gds"}
    reasons = {}
    features = engine.design_features(tmp_path, route, table, sources=reasons)
    names = [row["name"] for row in engine.select_steps(table, route, features, None, None)]
    return STEP in names, reasons.get("package_model_required")


def test_the_consumed_sso_declaration_selects_step_91_and_a_bare_die_does_not(tmp_path):
    selected, reason = _selected(tmp_path / "decl", {"sso": DECLARED}, {})
    assert selected and reason.endswith("package_rc_thermal_validity.json#/sso")
    selected, _ = _selected(tmp_path / "bad", {"sso": {"supply_pad_rlc": [0.1]}}, {})
    assert selected
    selected, reason = _selected(tmp_path / "bare", None, {"package_info": {"package_type": "NONE"}})
    assert not selected and "No declared package" in reason


def _pads(domain, ground, n, ground_pads):
    rows = [f"gf180mcu_fd_io__bi_24t u_{domain}_{k} (.A(data_{domain}_{k}),.PAD(out_{domain}_{k}),.OE(tie),"
            f".DVDD({domain}),.DVSS({ground}),.VDD(vcore),.VSS({ground}));" for k in range(n)]
    rows.append(f"gf180mcu_fd_io__dvdd p_{domain} (.DVDD({domain}),.DVSS({ground}));")
    rows += [f"gf180mcu_fd_io__dvss g_{domain}_{k} (.DVDD({domain}),.DVSS({ground}));" for k in range(ground_pads)]
    return "\n".join(rows)


def _worst(tmp_path, text):
    netlist = tmp_path / "pads.v"
    netlist.write_text("module chip();\n" + text + "\nendmodule\n")

    def show(group, facts, declared, value, pdk, directory, n, *, timeout_s):
        return {"switching": n, "quiet_output": group["outputs"][n]["pad_net"], "bounce_v": 0.1}
    with patch.object(S, "_subckt_pins", return_value=(PINS, "io.spice")), \
            patch.object(S.shutil, "which", return_value="/bin/ngspice"), patch.object(S, "simulate", side_effect=show):
        return S.execute(tmp_path, DECLARED, netlist=netlist, config=CONFIG, pdk_root="", directory=tmp_path)


def test_the_worst_group_is_most_switching_outputs_per_ground_pad(tmp_path):
    report = _worst(tmp_path, _pads("PA", "GA", 2, 1) + "\n" + _pads("PB", "GB", 5, 3))
    assert report["worst_group"]["ground_net"] == "GB" and report["switching"] == 4


def test_outputs_of_two_power_domains_sharing_a_ground_return_are_not_measured_by_name(tmp_path):
    report = _worst(tmp_path, _pads("PA", "G", 2, 1) + "\n" + _pads("PB", "G", 4, 0))
    assert report["status"] == "NOT_MEASURED" and "bounce_v" not in report
    assert report["worst_group"]["outputs"] == ["out_PA_0", "out_PA_1", "out_PB_0", "out_PB_1", "out_PB_2", "out_PB_3"]
    assert "IO power nets PA, PB" in report["reason"]


# Reviewer r2 controls (cx-rev-6): both were wrong on 8fb682b9.
def test_an_l1_false_flag_does_not_mask_the_consumed_sso_declaration_and_the_conflict_is_named(tmp_path):
    selected, reason = _selected(tmp_path, {"sso": DECLARED}, {"features": {"package_model_required": False}})
    assert selected
    assert "#/sso" in reason and "declares package_model_required=false" in reason
    import flow109_package_electrical as E
    report = E.execute(tmp_path, {"config": CONFIG, "directory": tmp_path / "sso"})
    assert "L1_DATASHEET.json#/features/package_model_required" in report["detail"]


def test_an_l1_false_flag_without_a_declaration_stays_unselected(tmp_path):
    selected, _ = _selected(tmp_path, None, {"features": {"package_model_required": False}})
    assert not selected


def test_an_unbonded_single_output_never_wins_over_a_group_that_switches_together(tmp_path):
    report = _worst(tmp_path, _pads("PS", "GS", 1, 0) + "\n" + _pads("PM", "GM", 5, 3))
    assert report["status"] == "PASS" and report["worst_group"]["ground_net"] == "GM" and report["switching"] == 4


def test_an_unbonded_group_that_could_switch_is_named_and_blocks_a_pass(tmp_path):
    report = _worst(tmp_path, _pads("PU", "GU", 3, 0) + "\n" + _pads("PM", "GM", 5, 3))
    assert report["worst_group"]["ground_net"] == "GM" and report["switching"] == 4
    assert report["status"] == "NOT_MEASURED" and "GU (3 outputs)" in report["reason"]


def test_only_a_design_without_two_outputs_on_one_return_is_not_applicable(tmp_path):
    report = _worst(tmp_path, _pads("PA", "GA", 1, 1) + "\n" + _pads("PS", "GS", 1, 0))
    assert report["status"] == "NOT_APPLICABLE"
