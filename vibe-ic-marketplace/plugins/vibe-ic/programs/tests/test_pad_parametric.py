"""Pad parametric measurements: pad discovery, the plan, the crediting rule and the STIL section."""
import json

import pytest

import pad_parametric as subject

NETLIST = """module chip (a, z);
 gf180mcu_fd_io__in_c u_in (.PAD(a), .PD(n1), .PU(n2), .Y(ya));
 gf180mcu_fd_sc_mcu7t5v0__tiel t1 (.ZN(n1));
 gf180mcu_fd_sc_mcu7t5v0__tiel t2 (.ZN(n2));
 gf180mcu_fd_io__bi_24t u_out (.A(d), .CS(n3), .IE(n3), .OE(n4), .PAD(z), .PD(n5), .PU(n6), .SL(n7));
 gf180mcu_fd_sc_mcu7t5v0__tiel t3 (.ZN(n3));
 gf180mcu_fd_sc_mcu7t5v0__tieh t4 (.Z(n4));
 gf180mcu_fd_sc_mcu7t5v0__tiel t5 (.ZN(n5));
 gf180mcu_fd_sc_mcu7t5v0__tiel t6 (.ZN(n6));
 gf180mcu_fd_sc_mcu7t5v0__tiel t7 (.ZN(n7));
endmodule
"""
CONFIG = {"SYNTH_TIEHI_CELL": "gf180mcu_fd_sc_mcu7t5v0__tieh/Z", "SYNTH_TIELO_CELL": "gf180mcu_fd_sc_mcu7t5v0__tiel/ZN"}


def test_pads_carry_each_control_pins_tie_value_and_driver():
    pads = {pad["instance"]: pad for pad in subject.chip_pads(NETLIST, CONFIG)}
    assert pads["u_in"]["port"] == "a"
    assert pads["u_in"]["controls"] == {"PD": {"value": 0, "tie": "t1.ZN", "tie_loads": 1},
                                        "PU": {"value": 0, "tie": "t2.ZN", "tie_loads": 1}}
    assert pads["u_out"]["controls"]["OE"] == {"value": 1, "tie": "t4.Z", "tie_loads": 1}
    assert pads["u_out"]["controls"]["CS"]["tie_loads"] == 2  # one tie feeds CS and IE


def test_the_plan_states_pdk_limits_in_stil_user_text():
    plan = subject.measurement_plan(subject.chip_pads(NETLIST, CONFIG))
    statements = {item["statement"] for item in plan}
    assert '"a" "IIL" "ForceV=0V" "Min=-5uA" "Max=5uA"' in statements
    assert '"z" "VOL" "SinkI=24mA" "Max=0.5V"' in statements
    assert '"z" "VOH" "SourceI=24mA" "Min=DVDD-0.8V"' in statements
    assert {item["kind"]: item.get("level", item.get("drive")) for item in plan if item["pin"] == "a"} == {"IIL": 0, "IIH": 1}


@pytest.mark.parametrize("inactive, kept, omitted", [(1, "IIH", "IIL"), (0, "IIL", "IIH")])
def test_scan_pad_measurements_do_not_pulse_reset(inactive, kept, omitted):
    from atpg_pattern_replay import Frame, NativeChain, Port, ReplayContext
    from serial_scan_stil import build_data

    pads = [pad for pad in subject.chip_pads(NETLIST, CONFIG) if pad["port"] == "a"]
    plan = subject.measurement_plan(pads)
    statements = {item["kind"]: item["statement"] for item in plan}
    ports = tuple(Port(name, "output" if name == "so" else "input", 0, 0)
                  for name in ("clk", "se", "si", "a", "so"))
    context = ReplayContext("chip", ports, NativeChain(("q0", "q1"), {}),
                            {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"},
                            {"signal": "a", "shift_value": inactive}, 40.0, (), sdc_text="""
create_clock -name core -period 40 [get_ports {clk}]
set_input_delay 8 -clock [get_clocks {core}] [get_ports {se si a}]
set_output_delay 8 -clock [get_clocks {core}] [get_ports {so}]
""")
    data, facts = build_data(context, [], (Frame((), ()),), 0, 0, parametric=plan)
    assert facts["parametric_statements"] == [statements[kept]]
    assert facts["parametric_unproduced"] == [statements[omitted]]
    assert [line for line in data.splitlines() if line.startswith(("F\t", "M\t"))] == [
        f"F\t010{inactive}X", "M\t" + statements[kept]]
    measured = subject.measured_statements({"cycles": [{"user": "ParametricMeasure", "text": text}
                                                       for text in facts["parametric_statements"]]})
    credit = subject.classify(pads, _results(pads), measured)
    assert set(credit["detected"]) == ({"u_in.PU sa1", "t2.ZN sa1"} if kept == "IIL" else set())


def _results(pads, pull_up_current=40e-6, free_current=1e-10, supply_fault=None):
    corners = list(subject.cell_data("gf180mcu_fd_io__in_c")["corners"])
    out = {}
    for pad in pads:
        ties = {pin: item["value"] for pin, item in sorted(pad["controls"].items())}
        key = pad["cell"] + ":" + ",".join(f"{pin}={value}" for pin, value in ties.items())
        pad["grading"] = key
        kinds = subject.cell_data(pad["cell"])["cells"][pad["cell"]]["measurements"]
        def state(value, supply=1e-9):
            return {c: {"pad": value, "supply_DVDD": supply} for c in corners}
        table = {"fault_free": {k: state(free_current if k.startswith("II") else (0.2 if k == "VOL" else 4.9))
                                for k in kinds}}
        for pin, value in ties.items():
            fault = f"{pin} sa{1 - value}"
            table[fault] = {k: dict(table["fault_free"][k]) for k in kinds}
            if pin == "PU" and "IIL" in kinds:
                table[fault]["IIL"] = state(pull_up_current, supply=pull_up_current)
            if supply_fault == pin:
                table[fault] = {k: state(table["fault_free"][k][corners[0]]["pad"], supply=3e-9) for k in kinds}
        out[key] = {"cell": pad["cell"], "spice": "pdk.spice", "ties": ties, "table": table,
                    "reaches": {pin: ["PAD", "Y"] for pin in ties}}
    return out


def _measured(pads):
    found = set()
    for item in subject.measurement_plan(pads):
        tokens = [json.loads(token) for token in item["statement"].split(" ")]
        found.add((tokens[0], tokens[1], tuple(tokens[2:])))
    return found


def test_a_pull_up_seen_by_the_read_back_leakage_measurement_is_credited_with_its_tie():
    pads = subject.chip_pads(NETLIST, CONFIG)
    content = subject.classify(pads, _results(pads), _measured(pads))
    assert {"u_in.PU sa1", "t2.ZN sa1"} <= set(content["detected"])
    assert content["evidence"]["u_in.PU sa1"]["measurement"] == "IIL"
    assert "u_in.PD sa1" in content["no_dc_effect"]


def test_without_the_measurement_in_the_read_back_stil_nothing_is_credited():
    pads = subject.chip_pads(NETLIST, CONFIG)
    measured = {item for item in _measured(pads) if item[1] != "IIL"}
    content = subject.classify(pads, _results(pads), measured)
    assert "u_in.PU sa1" not in content["detected"]


def test_a_fault_free_value_outside_the_limit_credits_nothing():
    pads = subject.chip_pads(NETLIST, CONFIG)
    content = subject.classify(pads, _results(pads, free_current=6e-6), _measured(pads))
    assert "u_in.PU sa1" not in content["detected"]


def test_a_supply_only_change_is_an_iddq_observation_not_a_detection():
    pads = subject.chip_pads(NETLIST, CONFIG)
    content = subject.classify(pads, _results(pads, supply_fault="PD"), _measured(pads))
    assert "u_out.PD sa1" in content["iddq_observations"]
    assert "u_out.PD sa1" not in content["detected"]
    ratios = [item["ratio"] for state in content["iddq_observations"]["u_out.PD sa1"]["supply_current"].values()
              for item in state.values()]
    assert ratios and all(ratio == pytest.approx(3.0) for ratio in ratios)


def test_a_tie_feeding_two_pins_is_not_credited_from_one_pins_result():
    pads = subject.chip_pads(NETLIST, CONFIG)
    content = subject.classify(pads, _results(pads), _measured(pads))
    everything = set(content["detected"]) | set(content["no_dc_effect"]) | set(content["iddq_observations"]) \
        | set(content["undetected"])
    assert "t3.ZN sa1" not in everything


def test_reach_follows_gates_channels_and_resistors_to_the_cell_outputs():
    cell = """.subckt pad A EN PAD Y VDD VSS
M1 n1 EN VDD VDD pfet_06v0 w=1u l=1u
M2 Y n1 VSS VSS nfet_06v0 w=1u l=1u
M3 PAD A VSS VSS nfet_06v0 w=1u l=1u
R1 n1 n2 1k
.ends
"""
    assert subject.reaches(cell, "EN") == ["Y"]
    assert subject.reaches(cell, "A") == ["PAD"]


def _pdk(tmp_path, header):
    spice = tmp_path / "pdk/gf180mcuD/libs.ref/gf180mcu_fd_io/spice"
    spice.mkdir(parents=True)
    (spice / "io.spice").write_text(f".subckt gf180mcu_fd_io__in_c {header}\n* body\n.ends\n")
    return {**CONFIG, "PDK_ROOT": str(tmp_path / "pdk"), "PDK": "gf180mcuD"}


def test_the_simulated_pin_order_is_the_pdk_netlists_own(tmp_path, monkeypatch):
    config = _pdk(tmp_path, "Y PU PAD PD VSS VDD DVSS DVDD")
    decks = []
    monkeypatch.setattr(subject, "_run", lambda directory, name, deck, probes: decks.append(deck) or {
        probe: 0.0 for probe in probes})
    pads = [pad for pad in subject.chip_pads(NETLIST, config) if pad["cell"].endswith("in_c")]
    subject.grade_cells(tmp_path / "work", pads, config)
    assert decks and all("XDUT Y PU PAD PD VSS VDD DVSS DVDD gf180mcu_fd_io__in_c" in deck for deck in decks)


def test_a_pdk_netlist_pin_with_no_known_role_refuses_the_grading(tmp_path, monkeypatch):
    config = _pdk(tmp_path, "DVDD DVSS PAD PD PU VDD VSS Y IE")
    monkeypatch.setattr(subject, "_run", lambda *args: pytest.fail("no simulation with an unknown pin"))
    pads = [pad for pad in subject.chip_pads(NETLIST, config) if pad["cell"].endswith("in_c")]
    with pytest.raises(ValueError, match="IE"):
        subject.grade_cells(tmp_path / "work", pads, config)


def test_pad_cells_without_parametric_data_are_listed_not_skipped(tmp_path):
    liberty = tmp_path / "io.lib"
    liberty.write_text('library (io) {\n cell ("gf180mcu_fd_io__in_s") {\n  pad_cell : true;\n'
                       '  pin ("PAD") {\n   is_pad : true;\n   direction : "input";\n  }\n }\n'
                       ' cell ("gf180mcu_fd_io__dvdd") {\n  pad_cell : true;\n  pin ("DVDD") {\n   is_pad : true;\n  }\n }\n'
                       ' cell ("gf180mcu_fd_io__in_c") {\n  pad_cell : true;\n  pin ("PAD") {\n   is_pad : true;\n  }\n }\n}\n')
    netlist = NETLIST.replace("endmodule", " gf180mcu_fd_io__in_s u_s1 (.PAD(b), .Y(yb));\n"
                              " gf180mcu_fd_io__in_s u_s2 (.PAD(c), .Y(yc));\n gf180mcu_fd_io__dvdd u_p ();\nendmodule")
    config = {**CONFIG, "PAD_LIBS": {"*_tt": [str(liberty)]}}
    assert subject.untested_pads(netlist, config) == {"gf180mcu_fd_io__in_s": 2}
    assert {pad["cell"] for pad in subject.chip_pads(netlist, config)} == {
        "gf180mcu_fd_io__in_c", "gf180mcu_fd_io__bi_24t"}
