"""A18 behavioral controls through the existing native dispatch (also on main)."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

import analog_native_flow as native


def put(root, rel, value):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if isinstance(value, dict) else value)
    return path


@pytest.mark.parametrize("key", (
    "design__power_grid_violation__count", "route__drc_errors", "design__disconnected_pin__count",
))
@pytest.mark.parametrize("bad_count", [None, "", float("nan"), False, 0.0, -1])
def test_unusable_native_count_cannot_pass_or_hide_a_measured_failure(key, bad_count):
    from analog_macro_top_run import _connectivity_verdict

    counts = {
        "design__power_grid_violation__count": 0,
        "route__drc_errors": 0,
        "design__disconnected_pin__count": 0,
    }
    assert _connectivity_verdict(counts)[0] == "PASS"
    if bad_count is None:
        del counts[key]
    else:
        counts[key] = bad_count
    assert _connectivity_verdict(counts)[0] == "NOT_MEASURED"
    for other in counts.keys() - {key}:
        assert _connectivity_verdict({**counts, other: 1})[0] == "FAIL"


def declaration(root):
    ports = {"sample": "input", "result": "output", "serial": "output", "VHI": "input", "VLO": "input",
             "supply": "inout", "VSS": "inout", "supply_io": "inout", "IOVSS": "inout"}
    macros = {}
    for master, pins, kind in (("stage_alpha", {"A": "SIGNAL", "Y": "SIGNAL", "VP": "POWER", "VG": "GROUND"}, "BLOCK"),
                               ("stage_beta", {"A": "SIGNAL", "Y": "SIGNAL", "VP": "POWER", "VG": "GROUND"}, "BLOCK"),
                               ("ref_decap", {"TOP": "SIGNAL", "VSS": "GROUND"}, "BLOCK"),
                               ("bond_cell", {"BOND": "SIGNAL", "CORE": "SIGNAL"}, "PAD")):
        lef = f"MACRO {master}\n CLASS {kind} ;\n SIZE 10 BY 20 ;\n"
        for pin, use in pins.items():
            lef += f" PIN {pin}\n  DIRECTION INOUT ;\n  USE {use} ;\n END {pin}\n"
        lef += f"END {master}\n"
        if master == "bond_cell":
            for auxiliary in ("corner_cell", "bond_filler"):
                lef += f"MACRO {auxiliary}\n CLASS PAD ;\n SIZE 10 BY 10 ;\n"
                lef += " PIN VP\n USE POWER ;\n END VP\n PIN VG\n USE GROUND ;\n END VG\n"
                lef += f"END {auxiliary}\n"
        macros[master] = {}
        for view, data in (("lef", lef), ("gds", "synthetic generation fixture; never executed"),
                           ("spice", f".subckt {master} " + " ".join(reversed(pins))
                            + ("\nCdeclared TOP VSS 25p" if master == "ref_decap" else "")
                            + f"\n.ends {master}\n")):
            path = put(root, f"views/{master}.{view}", data)
            macros[master][view] = str(path.relative_to(root))
    l9 = {"top_module": "neutral_core", "ports": [{"name": n, "direction": d} for n, d in ports.items()],
          "macros": macros, "ties": {"serial": "VSS"}, "instances": [
              {"name": "first", "master": "stage_alpha", "connections": {
                  "A": "sample", "Y": "between", "VP": "supply", "VG": "VSS"},
               "placement": {"location": [100, 100], "orientation": "N"}},
              {"name": "second", "master": "stage_beta", "connections": {
                  "A": "between", "Y": "result", "VP": "supply_io", "VG": "IOVSS"},
               "placement": {"location": [200, 200], "orientation": "FN"}},
              *[{"name": "decap_" + side, "master": "ref_decap",
                 "connections": {"TOP": "VHI" if side == "hi" else "VLO", "VSS": "VSS"},
                 "placement": {"location": [300 + 50 * i, 300], "orientation": "N"}}
                for i, side in enumerate(("hi", "lo"))]],
          "pad_instances": [{"name": f"bond_{n}", "master": "bond_cell", "terminal": "BOND",
                             "connections": {"BOND": n, "CORE": n}} for n in ports]}
    put(root, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    put(root, "phase1/generated_docs/L21_POWER_INTENT.json", {"fields": {"power_domains": [
        {"name": "analog", "power_net": "supply", "ground_net": "VSS"},
        {"name": "io", "power_net": "supply_io", "ground_net": "IOVSS"}],
        "hard_macro_supplies": [{"master": m, "pin": p, "rail": n}
                                for m in ("corner_cell", "bond_filler")
                                for p, n in (("VP", "supply_io"), ("VG", "IOVSS"))]}})
    answers = {"deliverable": "DIE", "top_cell": "neutral_core", "fp_sizing": "absolute",
               "die_area_um": [0, 0, 1000, 1000], "die_origin_um": [0, 0],
               "core_area_um": [50, 50, 950, 950],
               "pad_order_by_side": {"south": [f"bond_{n}" for n in ports], "north": [], "east": [], "west": []},
               "pad_signal_map": {f"bond_{n}": n for n in ports},
               "pad_site_name": "bond_site", "pad_corner_site_name": "corner_site",
               "pad_rotations": {"horizontal": "R0", "vertical": "R0", "corner": "R0"},
               "pad_corner_master": "corner_cell", "pad_fillers": ["bond_filler"], "pad_edge_spacing_um": 2}
    put(root, "input/submission_template/tapeout_declaration.json", {
        "schema": "vibe-ic/tapeout_declaration/1", "answers": answers,
        "answer_provenance": {k: {"answered_by": "owner", "citation": "synthetic owner declaration"} for k in answers}})
    return l9


@pytest.mark.parametrize("chain", [False, True])
def test_explicit_output_alias_reaches_native_verilog_and_spice(tmp_path, chain):
    import analog_macro_top_gen as producer
    l9 = declaration(tmp_path)
    l9["ties"] = {"serial": "result"}
    if chain:
        l9["ports"].append({"name": "mirror", "direction": "output"})
        l9["pad_instances"].append({"name": "bond_mirror", "master": "bond_cell",
                                    "terminal": "BOND",
                                    "connections": {"BOND": "mirror", "CORE": "mirror"}})
        l9["ties"]["mirror"] = "serial"
        path = tmp_path / "input/submission_template/tapeout_declaration.json"
        doc = json.loads(path.read_text())
        doc["answers"]["pad_signal_map"]["bond_mirror"] = "mirror"
        doc["answers"]["pad_order_by_side"]["south"].append("bond_mirror")
        put(tmp_path, path.relative_to(tmp_path), doc)
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    result = producer.generate(tmp_path)
    flat = Path(result["netlist"]).read_text()
    spice = Path(result["spice"]).read_text()
    for name in (["serial", "mirror"] if chain else ["serial"]):
        assert f"bond_{name} (.BOND({name}), .CORE(core__result))" in flat
        assert f"Xbond_{name} core__result {name} bond_cell" in spice
    compiler, runtime = shutil.which("iverilog"), shutil.which("vvp")
    assert compiler and runtime, "native Verilog tools required for alias behavior"
    mirror = ", .mirror(mirror)" if chain else ""
    checks = " || mirror !== result" if chain else ""
    bench = put(tmp_path, "alias_tb.v", """
module stage_alpha(input A, output Y, inout VP, VG); assign Y=A; endmodule
module stage_beta(input A, output Y, inout VP, VG); assign Y=A; endmodule
module ref_decap(inout TOP, VSS); endmodule
module tb;
reg sample; wire result, serial, mirror;
neutral_core dut(.sample(sample),.result(result),.serial(serial)""" + mirror + """);
initial begin
sample=0; #1; if(result !== 0 || serial !== result""" + checks + """) $fatal;
sample=1; #1; if(result !== 1 || serial !== result""" + checks + """) $fatal;
$display("NATIVE_ALIAS_PASS"); $finish;
end
endmodule
""")
    binary = tmp_path / "alias.vvp"
    subprocess.run([compiler, "-g2012", "-s", "tb", "-o", str(binary),
                    str(tmp_path / "phase3/analog_top/chip_top.v"), str(bench)],
                   check=True, capture_output=True, text=True)
    simulated = subprocess.run([runtime, str(binary)], check=True, capture_output=True, text=True)
    assert "NATIVE_ALIAS_PASS" in simulated.stdout


@pytest.mark.parametrize("ties", [
    {"serial": "serial"}, {"serial": "result", "result": "serial"},
    {"serial": "absent"}, {"sample": "result"}, {"serial": None},
    {"serial": []}, {"serial": True},
])
def test_invalid_output_alias_refuses_before_netlist(tmp_path, ties):
    import analog_macro_top_gen as producer
    l9 = declaration(tmp_path)
    l9["ties"] = ties
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    with pytest.raises(producer.Refusal, match="A18_TIE_INVALID"):
        producer.generate(tmp_path)
    assert not (tmp_path / "phase3/analog_top/chip_top.v").exists()


def dispatch(root, *, status="PASS", tamper=False):
    calls = []

    def run(program, argv, **kwargs):
        calls.append(program)
        output = put(root, "phase3/stage3/pnr/routed.def", "DESIGN chip_top ;\nEND DESIGN\n")
        put(root, "reports/phase3/analog_macro_top_run.json", {
            "producer": "analog_macro_top_run", "component_status": status,
            "reason": "native test result", "outputs": [str(output)]})
        if tamper:
            output.unlink()
        return {"returncode": 0, "missing_outputs": [], "outputs": []}

    options = {"features": {"digital_physical": False}, "config": {}}
    result = native._views("A18", root, {"name": "neutral"}, options, run)
    return result, calls, options


def test_a18_generates_two_macro_config_and_both_netlists(tmp_path):
    declaration(tmp_path)
    result, calls, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED", result
    assert result["native_evidence"]["component_status"] == "PASS"
    assert calls == ["analog_macro_top_run.py"]
    config = json.loads((tmp_path / "phase3/analog_top/librelane.json").read_text())
    assert config["DESIGN_NAME"] == "chip_top"
    assert config["MACROS"]["stage_alpha"]["instances"] == {
        "u_core__first": {"location": [100, 100], "orientation": "N"}}
    assert config["MACROS"]["stage_beta"]["instances"]["u_core__second"]["orientation"] == "FN"
    assert config["VDD_NETS"] == ["supply", "supply_io"]
    assert config["GND_NETS"] == ["VSS", "IOVSS"]
    assert config["PAD_SOUTH"][0] == "bond_sample"
    assert [Path(p).name for p in config["EXTRA_SPICE_MODELS"]] == ["bond_cell.spice"]
    assert config["PDN_ENABLE_GLOBAL_CONNECTIONS"] is False
    pdn = (tmp_path / "phase3/analog_top/pdn.tcl").read_text()
    assert "-net {supply_io} -inst_pattern {^u_core__second$}" in pdn
    assert "-net {IOVSS}" in pdn
    assert "eq {bond_filler}" in pdn and "findITerm {VG}" in pdn
    logical = (tmp_path / "phase3/analog_top/chip_top.v").read_text()
    assert "module neutral_core" in logical and "neutral_core u_core" in logical
    assert "assign serial = VSS;" in logical
    flat = (tmp_path / "phase3/analog_top/chip_top.physical.v").read_text()
    assert "stage_alpha u_core__first (.A(core__sample), .Y(between), .VP(supply), .VG(VSS));" in flat
    assert "bond_serial (.BOND(serial), .CORE(VSS))" in flat
    spice = (tmp_path / "phase3/analog_top/chip_top.spice").read_text()
    # The macro declares VG VP Y A, different from connection-map order.
    assert "Xu_core__first VSS supply between core__sample stage_alpha" in spice
    assert "Xu_core__second IOVSS supply_io core__result between stage_beta" in spice
    assert "Xbond_serial VSS serial bond_cell" in spice
    for side, ref, x in (("hi", "VHI", 300), ("lo", "VLO", 350)):
        name = "u_core__decap_" + side
        assert config["MACROS"]["ref_decap"]["instances"][name] == {
            "location": [x, 300], "orientation": "N"}
        assert f"ref_decap {name} (.TOP(core__{ref}), .VSS(VSS));" in flat
        assert f"X{name} VSS core__{ref} ref_decap" in spice
    assert "Cdeclared TOP VSS 25p" in (tmp_path / "views/ref_decap.spice").read_text()
    mapping = json.loads((tmp_path / "reports/phase3/io_pad_chip_top.json").read_text())
    assert (mapping["core_module"], mapping["chip_top_module"]) == ("neutral_core", "chip_top")
    assert result["measurements"]["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("filler_width,expected", [(1, 2.0), (10, None)])
def test_a18_declared_pads_close_on_the_pad_site(tmp_path, filler_width, expected):
    """Eight 10 um pads in 976 um: 99 um between them leaves 101.5 um corner gaps, which LibreLane refuses."""
    declaration(tmp_path)
    lef = tmp_path / "views/bond_cell.lef"
    head, tail = lef.read_text().split("MACRO bond_filler")
    lef.write_text(head + "MACRO bond_filler" + tail.replace("SIZE 10 BY", f"SIZE {filler_width} BY"))
    path = tmp_path / "input/submission_template/tapeout_declaration.json"
    record = json.loads(path.read_text())
    sides = record["answers"]["pad_order_by_side"]
    sides["west"] = [sides["south"].pop()]
    path.write_text(json.dumps(record))
    import analog_macro_top_gen as top

    top.generate(tmp_path)
    config = json.loads((tmp_path / "phase3/analog_top/librelane.json").read_text())
    assert config.get("PAD_SPACING_MULTIPLE") == expected


@pytest.mark.parametrize("view", ["gds", "lef", "spice"])
@pytest.mark.parametrize("master", ["stage_beta", "ref_decap"])
def test_a18_missing_macro_view_refuses_by_master_and_view(tmp_path, view, master):
    declaration(tmp_path)
    path = tmp_path / f"views/{master}.{view}"
    path.unlink()
    result, calls, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED"
    assert result["detail"] == f"A18_MACRO_VIEW_ABSENT: {master}: {view}: {path}"
    assert calls == []
    assert not (tmp_path / "phase3/analog_top/chip_top.spice").exists()


@pytest.mark.parametrize("mutation, expected", [("top", "A18_CORE_TOP_MISMATCH"),
    ("ground", "A18_IDENTIFIER_INVALID"), ("pin", "A18_CONNECTIVITY_INCOMPLETE"),
    ("supply", "A18_SUPPLY_UNDECLARED"), ("placement", "A18_MACRO_PLACEMENT_ABSENT")])
def test_a18_refuses_undeclared_or_inconsistent_intent(tmp_path, mutation, expected):
    l9 = declaration(tmp_path)
    if mutation == "top":
        l9["top_module"] = "chip_top"
    elif mutation == "pin":
        del l9["instances"][0]["connections"]["VG"]
    elif mutation == "supply":
        l9["instances"][0]["connections"]["VG"] = "invented_return"
    elif mutation == "placement":
        del l9["instances"][0]["placement"]
    elif mutation == "ground":
        put(tmp_path, "phase1/generated_docs/L21_POWER_INTENT.json", {"fields": {"power_domains": [
            {"name": "analog", "power_net": "supply", "ground_net": None}]}})
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    result, calls, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED"
    assert result["detail"].startswith(expected + ":"), result
    assert calls == []


@pytest.mark.parametrize("status,tamper", [("FAIL", False), ("PASS", True)])
def test_a18_does_not_promote_native_failure_or_changed_outputs(tmp_path, status, tamper):
    declaration(tmp_path)
    result, _, _ = dispatch(tmp_path, status=status, tamper=tamper)
    assert result["status"] == "FAIL", result


def test_a18_runs_chip_once_for_multiple_block_rows(tmp_path):
    declaration(tmp_path)
    first, calls, options = dispatch(tmp_path)
    second = native._views("A18", tmp_path, {"name": "other"}, options,
                           lambda *a, **k: pytest.fail("chip producer repeated"))
    assert first["status"] == second["status"] == "NOT_MEASURED"
    assert len(calls) == 1
    second["status"] = "FAIL"
    assert first["status"] == "NOT_MEASURED"


def test_a18_requires_the_generated_pad_cells_supply_bindings(tmp_path):
    declaration(tmp_path)
    path = tmp_path / "phase1/generated_docs/L21_POWER_INTENT.json"
    l21 = json.loads(path.read_text())
    l21["fields"]["hard_macro_supplies"] = []
    put(tmp_path, str(path.relative_to(tmp_path)), l21)
    result, calls, _ = dispatch(tmp_path)
    assert result["detail"].startswith("A18_AUX_SUPPLY_ABSENT: bond_filler.VP:"), result
    assert calls == []


def test_unchanged_precheck_reads_the_core_wrapper_mapping(tmp_path):
    declaration(tmp_path)
    result, _, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED", result
    assert result["native_evidence"]["component_status"] == "PASS"
    import general_precheck
    assert general_precheck._recorded_physical_top(tmp_path)["core"] == "neutral_core"


def test_checked_in_registry_dispatches_to_the_macro_top_producer(tmp_path):
    from _hostpaths import require_repo
    registry = json.loads(require_repo("vibe-ic-marketplace", "plugins", "vibe-ic",
                                      "flow", "steps.json").read_text())
    row = next(r for r in registry["steps"] if r.get("legacy_id", {}).get("registry") == "A18")
    assert row["tool"] == {"kind": "adapter", "adapter": "analog",
                           "step": "analog_top_interconnect_pads_and_power"}
    declaration(tmp_path)
    result = native._views("A18", tmp_path, {"name": "neutral"},
        {"features": {"digital_physical": True}, "config": {}},
        lambda *a, **k: pytest.fail("digital top must retain ownership"))
    assert result["status"] == "NOT_APPLICABLE"


def test_a18_waits_for_all_a17_writers(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    declaration(tmp_path)
    put(tmp_path, "phase3/analog/analog_block_list.json", {"blocks": [
        {"name": "first", "type": "amplifier"}, {"name": "second", "type": "amplifier"}]})
    put(tmp_path, "input/analog_flow.json", {"workers": 2})
    first_done = threading.Event()
    completed = set()

    def dispatch_step(step, project, block, options, run):
        if step == "A17":
            if block["name"] == "second":
                assert first_done.wait(2)
                threading.Event().wait(0.05)
            completed.add(block["name"])
            if block["name"] == "first":
                first_done.set()
        elif step == "A18":
            assert completed == {"first", "second"}, "chip assembly raced an A17 writer"
        return {"status": "PASS", "outputs": []}

    monkeypatch.setattr(native, "_dispatch", dispatch_step)
    result = native.run_window(tmp_path, SimpleNamespace(entry_step="A17", exit_step="A18",
        blocks="", pdk="", container=""), features={"digital_physical": False})
    assert result["window_verdict"] == "PASS"


@pytest.mark.parametrize("component_status,expected", [("PASS", "NOT_MEASURED"), ("FAIL", "FAIL")])
def test_macro_implementation_cannot_claim_row_signoff(tmp_path, component_status, expected):
    declaration(tmp_path)
    result, _, _ = dispatch(tmp_path, status=component_status)
    assert result["status"] == expected
    assert result["measurements"]["status"] == "NOT_MEASURED"


def test_a18_accepts_separate_view_bindings_without_changing_instances(tmp_path):
    l9 = declaration(tmp_path)
    catalog = l9.pop("macros")
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    put(tmp_path, "input/analog_flow.json", {"analog_top": {"macros": catalog}})
    result, _, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED", result
    assert result["native_evidence"]["component_status"] == "PASS"
    intent = json.loads((tmp_path / "phase3/analog_top/pdn_intent.json").read_text())
    assert intent["core_instances"] == ["u_core__first", "u_core__second", "u_core__decap_hi", "u_core__decap_lo"]
    assert [(d["power_net"],d["ground_net"]) for d in intent["domains"]] == [("supply","VSS"),("supply_io","IOVSS")]
    spice = (tmp_path / "phase3/analog_top/chip_top.spice").read_text()
    assert "Xu_core__decap_hi" in spice and "Xu_core__decap_lo" in spice


def test_a18_reports_all_missing_external_views_by_master(tmp_path):
    declaration(tmp_path)
    put(tmp_path, "input/analog_flow.json", {"analog_top": {"macros": {
        "required_filter": {}, "required_reference": {}}}})
    result, calls, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED", result
    assert result["detail"].startswith("A18_MACRO_VIEW_ABSENT:"), result
    for master in ("required_filter", "required_reference"):
        for view in ("gds", "lef", "spice"):
            assert f"{master}: {view}: not declared" in result["detail"]
    assert calls == []


def test_a18_external_views_cannot_supply_missing_l9_instances(tmp_path):
    l9 = declaration(tmp_path)
    catalog = l9.pop("macros")
    del l9["instances"]
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    put(tmp_path, "input/analog_flow.json", {"analog_top": {"macros": catalog}})
    result, calls, _ = dispatch(tmp_path)
    assert result["status"] == "NOT_MEASURED", result
    assert result["detail"].startswith("A18_INSTANCES_ABSENT:"), result
    assert calls == []


def test_native_final_pdn_failure_is_blocking(tmp_path, monkeypatch):
    import subprocess
    import analog_macro_top_pdn as pdn
    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1,command)
    monkeypatch.setattr(pdn.subprocess,"run",fail)
    import sys
    from types import SimpleNamespace as N
    block = _fake_block({"supply_renamed": "POWER", "return_renamed": "GROUND"}, [])
    monkeypatch.setitem(sys.modules, "odb", N(dbDatabase=N(create=lambda: N(getChip=lambda: N(getBlock=lambda: block))),
                                              read_db=lambda db, p: None))
    with pytest.raises(subprocess.CalledProcessError):
        pdn.check(tmp_path / "native.odb",["supply_renamed","return_renamed"],tmp_path,"openroad")
    script = (tmp_path / "check-final-pdn.tcl").read_text()
    assert "check_power_grid -net {supply_renamed}" in script
    assert "check_power_grid -net {return_renamed}" in script
    assert "exit $failed" in script


def test_pad_only_rail_preserves_each_declared_supply_landing(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace as Object
    import analog_macro_top_pdn as pdn

    pins = []
    term = Object(getBPins=lambda: pins)
    net = Object(getSWires=lambda: [])
    block = Object(findNet=lambda name: net, findBTerm=lambda name: term,
                   findInst=lambda name: Object(findITerm=lambda terminal: name))
    database = Object(getChip=lambda: Object(getBlock=lambda: block))

    def new_pin(term):
        pin = Object(setPlacementStatus=lambda status: None)
        pins.append(pin)
        return pin

    odb = Object(
        dbDatabase=Object(create=lambda: database),
        read_db=lambda *args: None, write_db=lambda *args: None, write_def=lambda *args: None,
        dbSWire=Object(create=lambda *args: object()),
        dbBPin=Object(create=new_pin, destroy=lambda pin: pins.remove(pin)),
        dbBox=Object(create=lambda pin, layer, *coords: setattr(pin, "landing", coords)),
        dbSBox=Object(create=lambda *args: None))
    monkeypatch.setitem(sys.modules, "odb", odb)
    monkeypatch.setattr(pdn, "loaded_rails", lambda *args: set())
    monkeypatch.setattr(pdn, "connect_pad_ties", lambda *args: None)
    monkeypatch.setattr(pdn, "drop_vias_inside_pads", lambda *args: 0)
    landings = {"pad_supply_a": (0, 0, 2, 2), "pad_supply_b": (10, 0, 12, 2)}
    monkeypatch.setattr(pdn, "bond_geometry", lambda name, side: ("metal", landings[name]))
    monkeypatch.setattr(pdn, "box", lambda rect: rect)
    intent = {"rails": {"supply_io": "POWER"}, "pads": [
        {"name": name, "port": "supply_io", "terminal": "bond", "side": "south"}
        for name in landings]}
    pdn.finish(tmp_path / "native.odb", intent, {}, tmp_path)
    assert [pin.landing for pin in pins] == list(landings.values())


@pytest.mark.parametrize("rail_name", ["regulated", "unnamed_supply"])
@pytest.mark.parametrize("missing_side", [None, "west"])
def test_internal_regulator_rail_needs_straps_not_external_pad_bands(tmp_path, rail_name, missing_side):
    regulator_pad_scene(tmp_path, rail_name, missing_side, expose_output=False)


@pytest.mark.parametrize("rail_name", ["regulated", "unnamed_supply"])
@pytest.mark.parametrize("missing_side", [None, "west"])
def test_regulator_output_signal_pad_does_not_require_pg_band(tmp_path, rail_name, missing_side):
    regulator_pad_scene(tmp_path, rail_name, missing_side, expose_output=True)


def regulator_pad_scene(tmp_path, rail_name, missing_side, expose_output):
    """Reviewer counterexample: an internal regulator output feeds a macro PG pin."""
    import analog_macro_top_pdn as pdn
    from librelane_contract import Refusal
    odb = pytest.importorskip("odb")
    lef = '''VERSION 5.8 ;
BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER M1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 2 ; WIDTH 1 ; SPACING 1 ; END M1
LAYER C1 TYPE CUT ; SPACING 0.2 ; END C1
LAYER M2 TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 2 ; WIDTH 1 ; SPACING 1 ; END M2
'''
    lef += """VIA VIA12 DEFAULT
 LAYER M1 ; RECT -0.5 -0.5 0.5 0.5 ;
 LAYER C1 ; RECT -0.1 -0.1 0.1 0.1 ;
 LAYER M2 ; RECT -0.5 -0.5 0.5 0.5 ;
END VIA12
"""
    for master, kind, pins in [
        ("pad_cell", "PAD", {"VP": "POWER", "VG": "GROUND"}),
        ("regulator_cell", "BLOCK", {"IN": "POWER", "OUT": "POWER", "VG": "GROUND"}),
        ("load_cell", "BLOCK", {"VP": "POWER", "VG": "GROUND"}),
        ("output_pad", "PAD", {"OBSERVE": "SIGNAL"}),
    ]:
        lef += f'MACRO {master}\n CLASS {kind} ; ORIGIN 0 0 ; SIZE 10 BY 10 ;\n'
        for i, (pin, use) in enumerate(pins.items()):
            x = 1 + 2*i
            lef += f' PIN {pin}\n DIRECTION INOUT ; USE {use} ; PORT LAYER M2 ; RECT {x} 1 {x+1} 2 ; END\n END {pin}\n'
        lef += f'END {master}\n'
    source = tmp_path / "neutral.lef"
    source.write_text(lef + "END LIBRARY\n")
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(source))
    block = odb.dbBlock.create(odb.dbChip.create(db, db.getTech()), "internal_supply_top")
    block.setDefUnits(1000)
    block.setDieArea(odb.Rect(0, 0, 1000000, 1000000))
    block.setCoreArea(odb.Rect(100000, 100000, 900000, 900000))
    rails = {"external_supply": "POWER", "external_return": "GROUND", rail_name: "POWER"}
    nets = {}
    for name, kind in rails.items():
        net = odb.dbNet.create(block, name)
        net.setSigType(kind)
        net.setSpecial()
        nets[name] = net
    def place(name, master, x, y, connections):
        inst = odb.dbInst.create(block, db.findMaster(master), name)
        inst.setLocation(x*1000, y*1000)
        inst.setPlacementStatus("FIRM")
        for pin, net in connections.items():
            inst.findITerm(pin).connect(nets[net])
        return inst
    pads = []
    for side, x, y in [("south", 500, 40), ("east", 950, 500), ("north", 500, 950), ("west", 40, 500)]:
        if side == missing_side:
            continue
        name = "pad_" + side
        place(name, "pad_cell", x, y, {"VP": "external_supply", "VG": "external_return"})
        pads.append({"name": name, "side": side, "port": "external_supply", "terminal": "VP"})
        pads.append({"name": name, "side": side, "port": "external_return", "terminal": "VG"})
    regulator = place("regulator", "regulator_cell", 300, 300,
                      {"IN": "external_supply", "OUT": rail_name, "VG": "external_return"})
    load = place("load", "load_cell", 500, 500, {"VP": rail_name, "VG": "external_return"})
    assert regulator.findITerm("OUT").getNet() == load.findITerm("VP").getNet()
    if expose_output:
        place("output_pad", "output_pad", 750, 89, {"OBSERVE": rail_name})
        pads.append({"name": "output_pad", "side": "south", "port": rail_name, "terminal": "OBSERVE"})
    source = tmp_path / "input.odb"
    odb.write_db(db, str(source))
    config = {"PDN_VERTICAL_LAYER": "M2", "PDN_HORIZONTAL_LAYER": "M1"}
    for axis in ("V", "H"):
        for key, value in [("WIDTH", 1), ("PITCH", 20), ("OFFSET", 2), ("SPACING", 2)]:
            config['PDN_' + axis + key] = value
        for key, value in [("WIDTH", 1), ("SPACING", 1), ("OFFSET", 2)]:
            config['PDN_CORE_RING_' + axis + key] = value
    intent = {"rails": rails, "core_instances": ["regulator", "load"], "pads": pads}
    recipe = tmp_path / "pdn.tcl"
    if missing_side:
        with pytest.raises(Refusal, match="A18_PAD_PG_BAND_ABSENT.*external_supply"):
            pdn.prepare_recipe(source, config, intent, "", recipe)
        return
    pdn.prepare_recipe(source, config, intent, "", recipe)
    lines = recipe.read_text().splitlines()
    macro_grids = [line for line in lines if line.startswith("define_pdn_grid -macro")]
    assert len(macro_grids) == 1
    assert "regulator load" in macro_grids[0]
    assert any(line.startswith("add_pdn_connect -grid a18_macros ") for line in lines)
    stripes = [line for line in lines if line.startswith("add_pdn_stripe")]
    rings = [line for line in lines if line.startswith("add_pdn_ring")]
    assert len(stripes) == 2 and all(rail_name in line for line in stripes)
    assert len(rings) == 3
    assert all(rail_name not in line for line in rings[1:])
    assert (rail_name in rings[0]) == expose_output
    if expose_output:
        assert "external_supply" not in rings[0], "this rail already has its own pad-band ring"
        assert "external_return" not in rings[0], "this rail already has its own pad-band ring"
    assert all(rail in "\n".join(rings) for rail in ("external_supply", "external_return"))
    import shutil
    import subprocess
    openroad = shutil.which("openroad")
    assert openroad, "The native image must provide OpenROAD"
    script = tmp_path / "run-pdn.tcl"
    output = tmp_path / "grid.odb"
    script.write_text(f"read_db {{{source}}}\n" + recipe.read_text()
                      + f"pdngen\nwrite_db {{{output}}}\n")
    result = subprocess.run([openroad, "-exit", str(script)], capture_output=True, text=True)
    (tmp_path / "pdngen.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    db = odb.dbDatabase.create()
    odb.read_db(db, str(output))
    internal = db.getChip().getBlock().findNet(rail_name)
    shapes = [shape for wire in internal.getSWires() for shape in wire.getWires()]
    assert any(not shape.isVia() for shape in shapes), "internal rail has no native straps"
    assert any(shape.isVia() for shape in shapes), "internal rail straps are not joined"
    if expose_output:
        native_rings = [shape for shape in shapes if not shape.isVia()
                        and shape.getWireShapeType() == "RING"]
        assert native_rings
        assert min(shape.yMin() for shape in native_rings) >= 99000, (
            "The unbanded supply ring crosses the output pad body instead of its core-facing side")


def test_generator_keeps_regulator_output_internal_in_pdn_intent(tmp_path):
    from analog_macro_top_gen import generate
    l9 = declaration(tmp_path)
    l9["instances"][0]["connections"]["Y"] = "regulated"
    l9["instances"][1]["connections"].update(A="sample", VP="regulated")
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    lef = tmp_path / "views/stage_alpha.lef"
    lef.write_text(lef.read_text().replace(
        "PIN Y\n  DIRECTION INOUT ;\n  USE SIGNAL",
        "PIN Y\n  DIRECTION INOUT ;\n  USE POWER"))
    l21 = tmp_path / "phase1/generated_docs/L21_POWER_INTENT.json"
    power = json.loads(l21.read_text())
    power["fields"]["power_rails"] = [{"name": "regulated", "kind": "POWER"}]
    l21.write_text(json.dumps(power))
    assert generate(tmp_path)["verdict"] == "WROTE"
    intent = json.loads((tmp_path / "phase3/analog_top/pdn_intent.json").read_text())
    assert intent["rails"]["regulated"] == "POWER"
    assert all(pad["port"] != "regulated" for pad in intent["pads"])
    flat = (tmp_path / "phase3/analog_top/chip_top.physical.v").read_text()
    assert ".Y(regulated)" in flat and ".VP(regulated)" in flat


def test_completed_chip_state_is_read_by_the_later_die_rows(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import vibeic_temp
    import flow_native_analog_die as die
    declaration(tmp_path)
    run_root = tmp_path / "run"
    attempt = run_root / "analog_top_interconnect_pads_and_power" / "native_0"
    monkeypatch.setattr(vibeic_temp, "current_run", lambda *args, **kwargs: run_root)

    def run(program, argv, **kwargs):
        # The producer publishes its completed native State in the directory it is given.
        published = Path(argv[argv.index("--state-dir") + 1])
        put(published, "state_out.json", {"odb": "chip_top.odb"})
        put(published, "config.json", {"DESIGN_NAME": "chip_top"})
        put(tmp_path, "reports/phase3/analog_macro_top_run.json", {
            "producer": "analog_macro_top_run", "component_status": "PASS", "outputs": []})
        return {"returncode": 0, "missing_outputs": [], "outputs": []}

    options = {"features": {"digital_physical": False}, "config": {}, "attempt_dir": str(attempt)}
    native._views("A18", tmp_path, {"name": "neutral"}, options, run)
    monkeypatch.setitem(sys.modules, "librelane.state",
                        SimpleNamespace(State=SimpleNamespace(load=lambda data: data)))
    for later in ("routed_candidate_physical_checks", "stream_out", "final_geometry_rc_and_pex"):
        assert die._earlier_state(tmp_path, later) == ({"odb": "chip_top.odb"}, {"DESIGN_NAME": "chip_top"})


def _fake_block(nets, pins):
    from types import SimpleNamespace as N
    net_objs = {name: N(getName=lambda name=name: name, getSigType=lambda kind=kind: kind) for name, kind in nets.items()}
    terms = [N(getNet=lambda n=net_objs[pin[0]]: n,
               getMTerm=lambda kind=pin[1], name=(pin[2] if len(pin) > 2 else pin[0]):
               N(getSigType=lambda: kind, getName=lambda: name))
             for pin in pins]
    return N(getNets=lambda: list(net_objs.values()), getInsts=lambda: [N(getITerms=lambda: terms)])


def test_every_supply_net_the_layout_carries_is_in_the_checked_rails():
    import analog_macro_top_pdn as pdn
    block = _fake_block({"core": "POWER", "vss": "GROUND", "aux": "POWER", "sig": "SIGNAL", "bias": "SIGNAL"},
                        [("core", "POWER"), ("bias", "POWER")])
    # 'aux' is a typed supply net and 'bias' feeds a POWER pin; neither is in the intent.
    assert pdn.unlisted_supply_nets(block, ["core", "vss"]) == ["aux", "bias"]
    assert pdn.unlisted_supply_nets(block, ["core", "vss", "aux", "bias"]) == []


def test_a_supply_net_missing_from_the_intent_refuses_the_final_check(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace as N
    import analog_macro_top_pdn as pdn
    from librelane_contract import Refusal
    block = _fake_block({"core": "POWER", "vss": "GROUND", "aux": "POWER"}, [])
    fake = N(dbDatabase=N(create=lambda: N(getChip=lambda: N(getBlock=lambda: block))), read_db=lambda db, p: None)
    monkeypatch.setitem(sys.modules, "odb", fake)
    ran = []
    monkeypatch.setattr(pdn.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(Refusal, match="A18_SUPPLY_NET_NOT_CHECKED.*aux"):
        pdn.check(tmp_path / "x.odb", ["core", "vss"], tmp_path, "openroad")
    assert ran == []  # never reported as a checked grid
    pdn.check(tmp_path / "x.odb", ["core", "vss", "aux"], tmp_path, "openroad")
    assert len(ran) == 1


def test_pg_pins_on_a_rail_of_another_name_are_listed_by_the_final_check():
    """Leader ruling 2026-11-23: a pad ring's iovss on vss is a design fact; the
    final check lists it (receipt supply_pin_ties) so the row can state it."""
    import analog_macro_top_pdn as pdn
    block = _fake_block({"core": "POWER", "vss": "GROUND"},
                        [("vss", "GROUND", "iovss"), ("vss", "GROUND", "iovss"), ("vss", "GROUND", "vss"),
                         ("core", "POWER", "vdd")])
    assert pdn.supply_pin_ties(block, ["core", "vss"]) == [
        {"pin": "iovss", "rail": "vss", "count": 2}, {"pin": "vdd", "rail": "core", "count": 1}]


@pytest.mark.parametrize("spacing", [8, 2.5])
def test_analog_top_forwards_native_pad_spacing(tmp_path, spacing):
    import analog_macro_top_gen as producer
    declaration(tmp_path)
    put(tmp_path, "input/analog_flow.json", {"analog_top": {"pad_spacing_multiple_um": spacing}})
    producer.generate(tmp_path)
    config = json.loads((tmp_path / "phase3/analog_top/librelane.json").read_text())
    assert config["PAD_SPACING_MULTIPLE"] == spacing
    assignment = json.loads((tmp_path / "phase3/stage3/pnr/pad_assignment.json").read_text())
    assert assignment["PAD_SPACING_MULTIPLE"] == spacing


@pytest.mark.parametrize("invalid", [0, -1, -0.0, True, False, "4", None, [], {},
                                     float("nan"), float("inf"), -float("inf"), 10**400])
def test_invalid_pad_spacing_is_not_silently_replaced(tmp_path, invalid):
    import analog_macro_top_gen as producer
    declaration(tmp_path)
    put(tmp_path, "input/analog_flow.json", {"analog_top": {"pad_spacing_multiple_um": invalid}})
    with pytest.raises(producer.Refusal, match="PAD_SPACING"):
        producer.generate(tmp_path)


def _hard_macro(root, outline):
    l9 = declaration(root)
    path = root / "input/submission_template/tapeout_declaration.json"
    answers = {"deliverable": "HARDMACRO", "top_cell": l9["top_module"]}
    if outline is not None:
        answers.update(macro_area_um=outline, macro_origin_um=outline[:2])
    put(root, path.relative_to(root), {
        "schema": "vibe-ic/tapeout_declaration/1", "answers": answers,
        "answer_provenance": {k: {"answered_by": "owner", "citation": "synthetic owner declaration"}
                              for k in answers}})
    return l9


def test_hardmacro_owns_only_the_declared_core_and_boundary_pins(tmp_path):
    from analog_macro_top_gen import generate
    from analog_macro_top_run import MACRO_STEPS, STEPS

    rectangle = [50, 50, 950, 950]
    l9 = _hard_macro(tmp_path, rectangle)
    record = generate(tmp_path)
    assert record["deliverable"] == "HARDMACRO"
    config = json.loads(Path(record["config"]).read_text())
    assert config["DESIGN_NAME"] == record["chip_top_module"] == l9["top_module"]
    assert config["DIE_AREA"] == config["CORE_AREA"] == rectangle
    assert not [key for key in config if key.startswith("PAD_")]
    assert config["PDN_CORE_RING"] is False and config["PDN_CORE_RING_CONNECT_TO_PADS"] is False
    assert "bond_cell" not in config["MACROS"]
    assert config["MACROS"]["stage_alpha"]["instances"] == {"first": l9["instances"][0]["placement"]}
    assert "pad" not in record["execution"]
    flat = Path(record["netlist"]).read_text()
    assert flat.startswith("module neutral_core (") and "bond_" not in flat
    assert "stage_alpha first (.A(sample), .Y(between), .VP(supply), .VG(VSS));" in flat
    assert "assign serial = VSS;" in flat
    assert "V_alias_0 serial VSS 0" in Path(record["spice"]).read_text()
    intent = json.loads((tmp_path / "phase3/analog_top/pdn_intent.json").read_text())
    assert intent["pads"] == [] and set(intent["core_instances"]) == {i["name"] for i in l9["instances"]}
    assert native._a18_io_supply(tmp_path)["status"] == "NOT_APPLICABLE"
    assert "OpenROAD.PadRing" in STEPS and "OpenROAD.PadRing" not in MACRO_STEPS
    assert MACRO_STEPS.index("OpenROAD.AnalogMacroPDN") < MACRO_STEPS.index("OpenROAD.IOPlacement")
    assert "Odb.ReportDisconnectedPins" in MACRO_STEPS


@pytest.mark.parametrize("outline,reason", [
    (None, "A18_GEOMETRY_ABSENT"), ([0, 0, 80, 80], "A18_MACRO_OUTSIDE_CORE")])
def test_hardmacro_needs_its_own_outline_and_retains_placement_checks(tmp_path, outline, reason):
    import analog_macro_top_gen as top

    _hard_macro(tmp_path, outline)
    with pytest.raises(top.Refusal) as refused:
        top.generate(tmp_path)
    assert refused.value.code == reason


@pytest.mark.parametrize("delivery", ["DIE", "HARDMACRO"])
def test_hardmacro_cannot_displace_owner_die_or_slot(tmp_path, delivery):
    import analog_macro_top_gen as top

    _hard_macro(tmp_path, [50, 50, 950, 950])
    owner = json.loads((tmp_path / top.DECLARATION_REL).read_text())
    owner["answers"]["deliverable"] = delivery
    if delivery == "HARDMACRO":
        owner["operator_template"] = {"slot": "booked"}
    put(tmp_path, "input/step_0_5ic_answers.json", owner)
    with pytest.raises((top.Refusal, top.td.DeliveryRouteContradiction)):
        top.generate(tmp_path)
    assert native._a18_io_supply(tmp_path)["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("kind", ["PAD POWER", "RING"])
def test_hardmacro_cannot_hide_pad_as_core_instance(tmp_path, kind):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    lef = tmp_path / l9["macros"]["stage_alpha"]["lef"]
    lef.write_text(lef.read_text().replace("CLASS BLOCK", "CLASS " + kind))
    with pytest.raises(top.Refusal) as refused:
        top.generate(tmp_path)
    assert refused.value.code == "A18_MACRO_CLASS_INVALID"
    assert native._a18_io_supply(tmp_path)["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("missing", ["sample", "VHI"])
def test_hardmacro_cannot_turn_a_declared_pin_into_an_internal_wire(tmp_path, missing):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    l9["top_ports"] = l9["top_module_pins"] = l9["ports"]
    l9["ports"] = [p for p in l9["ports"] if p["name"] != missing]
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    with pytest.raises(ValueError, match="selected interface port rosters disagree"):
        top.generate(tmp_path)
    assert native._a18_io_supply(tmp_path)["status"] == "NOT_MEASURED"


def test_hardmacro_resolves_real_nets_and_tied_pins_before_wrapper_aliases():
    from types import SimpleNamespace
    from analog_macro_top_run import _routed_net

    wires = {name: object() for name in ("sample", "core__sample", "result")}
    pins = {"serial": "result", "sample": "sample", "result": "result"}
    block = SimpleNamespace(findNet=wires.get, findBTerm=lambda name:
                            SimpleNamespace(getNet=lambda: wires[pins[name]]) if name in pins else None)
    for name in ("sample", "core__sample", "result"):
        assert _routed_net(block, name, True) is wires[name]
    for name in ("serial", "core__serial", "core__result"):
        assert _routed_net(block, name, True) is wires["result"]
    assert _routed_net(block, "core__serial", False) is None
    assert _routed_net(block, "core__core__sample", True) is None


@pytest.mark.parametrize("pad", [None, "io_cells"])
def test_hardmacro_rcx_loads_the_same_libraries_as_the_route(tmp_path, monkeypatch, pad):
    import sys
    from types import SimpleNamespace
    from analog_macro_top_rc import extract

    class Selected(Exception):
        pass

    def load(*args, **kwargs):
        assert kwargs["pdk"] == "tech" and kwargs["scl"] == "cells"
        assert ("pad" in kwargs) == (pad is not None)
        assert kwargs.get("pad") == pad
        raise Selected

    monkeypatch.setitem(sys.modules, "librelane.config", SimpleNamespace(
        Config=SimpleNamespace(load=load), universal_flow_config_variables=[]))
    monkeypatch.setitem(sys.modules, "librelane.steps.openroad", SimpleNamespace(
        RCX=SimpleNamespace(config_vars=[SimpleNamespace(name="RCX_RULESETS")])))
    selection = {"pdk": "tech", "scl": "cells"}
    if pad is not None:
        selection["pad"] = pad
    with pytest.raises(Selected):
        extract(None, tmp_path, None, {"DESIGN_NAME": "top", "PDK_ROOT": tmp_path}, selection, {"result"})


def test_hardmacro_place_one_complete_stripe_group_in_a_clear_column():
    from analog_macro_top_pdn import _stripe_offset

    # Three rails span 14 database units. Two rows of placed blocks cut every
    # default group. The open column starts at 87, leaving space for all three.
    blocks = [(12, 87), (16, 83)]
    assert _stripe_offset(10, 110, blocks, 3, 2, 4, 30, 5) == 22
    assert _stripe_offset(10, 110, blocks, 3, 2, 4, 30, 23) == 23
    # Leave the PDK pattern to the tool if no full column fits.
    assert _stripe_offset(10, 105, blocks, 3, 2, 4, 30, 5) == 5


def test_hardmacro_without_pad_views_skips_die_spacing(tmp_path):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    del l9["pad_instances"]
    del l9["macros"]["bond_cell"]
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    record = top.generate(tmp_path)
    assert not (tmp_path / top.PAD_RECORD).exists()
    assert not (tmp_path / "phase3/stage3/pnr/pad_assignment.json").exists()
    assert "PAD_SPACING_MULTIPLE" not in json.loads(Path(record["config"]).read_text())


def test_hardmacro_cannot_hide_constrained_terminal_in_all_rosters(tmp_path):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    l9["ports"] = [p for p in l9["ports"] if p["name"] != "sample"]
    l9["top_ports"] = l9["top_module_pins"] = l9["ports"]
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    put(tmp_path, "requirements/analog_top_route/analog_sensitive_route_constraints.json",
        {"limits": {"core__sample": {"max": 500}}, "units": {"core__sample": "um"}})
    with pytest.raises(top.Refusal, match="sample"):
        top.generate(tmp_path)


@pytest.mark.parametrize("comment", ["", "  # DIRECTION INOUT ;\n"])
def test_hardmacro_cannot_collapse_two_driven_outputs(tmp_path, comment):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    l9["ties"] = {"serial": "result"}
    l9["instances"][0]["connections"]["Y"] = "serial"
    l9["instances"][1]["connections"]["A"] = "sample"
    for master in ("stage_alpha", "stage_beta"):
        lef = tmp_path / l9["macros"][master]["lef"]
        prefix = comment if master == "stage_alpha" else ""
        lef.write_text(lef.read_text().replace("PIN Y\n  DIRECTION INOUT", f"PIN Y\n{prefix}  DIRECTION OUTPUT"))
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    with pytest.raises(top.Refusal, match="serial"):
        top.generate(tmp_path)


@pytest.mark.parametrize("declarations,can_alias", [
    ("DIRECTION INPUT ;", True),
    ('PROPERTY NOTE "DIRECTION OUTPUT ; PIN X END Y" ; DIRECTION INPUT ;', True),
    ('PROPERTY NOTE "quoted # text ; DIRECTION OUTPUT" ; DIRECTION INPUT ;', True),
    ("# DIRECTION OUTPUT ;\n DIRECTION INPUT ;", True),
    ('PROPERTY NOTE "DIRECTION INOUT" ; DIRECTION OUTPUT ;', False),
    ('PROPERTY NOTE "DIRECTION INPUT" ; DIRECTION INOUT ;', False),
    ('PROPERTY NOTE "DIRECTION INPUT" ;', False),
    ("DIRECTION INPUT ; DIRECTION OUTPUT ;", False),
    ("DIRECTION OUTPUT ; DIRECTION INPUT ;", False),
    ("DIRECTION INPUT ; DIRECTION INPUT ;", False),
    ("DIRECTION INPUT ; PORT LAYER M1 ; RECT 0 0 1 1 ; END DIRECTION OUTPUT ;", False),
    ("DIRECTION OUTPUT TRISTATE ;", False),
    ("DIRECTION INOUT ;", False),
    ("DIRECTION OUTPUT ;", False),
    ("DIRECTION FEEDTHRU ;", False),
    ("", False),
])
def test_hardmacro_alias_requires_its_own_authoritative_input_direction(tmp_path, declarations, can_alias):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    l9["ties"] = {"serial": "result"}
    l9["instances"][0]["connections"]["Y"] = "serial"
    l9["instances"][1]["connections"]["A"] = "sample"
    for master, declaration in (("stage_alpha", declarations), ("stage_beta", "DIRECTION OUTPUT ;")):
        lef = tmp_path / l9["macros"][master]["lef"]
        original = lef.read_text()
        original = "PROPERTYDEFINITIONS\n PIN NOTE STRING ;\nEND PROPERTYDEFINITIONS\n" + original
        lef.write_text(original.replace("PIN Y\n  DIRECTION INOUT ;", f"PIN Y\n  {declaration}"))
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    if can_alias:
        record = top.generate(tmp_path)
        assert ".Y(result)" in Path(record["netlist"]).read_text()
    else:
        with pytest.raises(top.Refusal, match=r"serial.*first.Y") as refused:
            top.generate(tmp_path)
        assert refused.value.code == "A18_TIE_INVALID"


def test_hardmacro_constraint_can_name_a_literal_internal_net(tmp_path):
    import analog_macro_top_gen as top

    l9 = _hard_macro(tmp_path, [50, 50, 950, 950])
    l9["instances"][0]["connections"]["Y"] = "core__sample"
    l9["instances"][1]["connections"]["A"] = "core__sample"
    put(tmp_path, "phase1/generated_docs/L9_INTEGRATION_SPEC.json", l9)
    put(tmp_path, "requirements/analog_top_route/analog_sensitive_route_constraints.json",
        {"limits": {"core__sample": {"max": 500}}})
    record = top.generate(tmp_path)
    assert "wire core__sample;" in Path(record["netlist"]).read_text()
    assert record["deliverable"] == "HARDMACRO"


def test_macro_top_retains_only_native_antenna_variable_declarations():
    from types import SimpleNamespace
    from analog_macro_top_run import _antenna_config_vars

    def var(name, default=None):
        return SimpleNamespace(name=name, default=default)
    existing = var("DESIGN_NAME")
    runset = var("KLAYOUT_ANTENNA_RUNSET")
    defines = var("KLAYOUT_ANTENNA_DEFINES", {})
    required = var("KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED", False)
    error = var("ERROR_ON_KLAYOUT_ANTENNA", True)
    duplicate = var("KLAYOUT_ANTENNA_RUNSET", "not-the-producer-declaration")
    unrelated = var("KLAYOUT_REDUNDANT_OTHER")
    def step(*values):
        return SimpleNamespace(get_all_config_variables=lambda: values)
    base = [existing]
    factory = {"KLayout.Antenna": step(runset, defines, required, unrelated),
               "Checker.KLayoutAntenna": step(duplicate, error)}
    assert _antenna_config_vars(base, factory) == [existing, runset, defines, required, error]
    assert base == [existing]
    assert runset.default is None and required.default is False and error.default is True
    # No new defaults or invented step when the optional registered consumer is absent.
    assert _antenna_config_vars(base, {}) == base
    assert _antenna_config_vars(base, {"Checker.KLayoutAntenna": step(runset, error)}) == [existing, runset, error]
    # Preserve inherited declaration identity/defaults; never replace user or base policy.
    explicit = var("ERROR_ON_KLAYOUT_ANTENNA", False)
    assert _antenna_config_vars([existing, explicit], factory) == [existing, explicit, runset, defines, required]


def test_macro_top_native_antenna_config_is_resolved_not_overridden(tmp_path):
    """Actual LibreLane config semantics; no native tool execution."""
    import pytest
    from analog_macro_top_run import _antenna_config_vars
    pytest.importorskip("librelane")
    from librelane.config import Config
    from librelane.flows import SequentialFlow
    from librelane.steps import Step
    import os
    pdk_root = os.environ.get("PDK_ROOT")
    if not pdk_root or not Path(pdk_root, "ihp-sg13g2").is_dir():
        pytest.skip("native IHP PDK is not installed")
    owner = _antenna_config_vars(SequentialFlow.config_vars, Step.factory)
    names = {v.name for v in owner}
    assert {"KLAYOUT_ANTENNA_RUNSET", "KLAYOUT_ANTENNA_DEFINES", "KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED", "ERROR_ON_KLAYOUT_ANTENNA"} <= names
    raw = {"meta": {"version": 2}, "DESIGN_NAME": "neutral_macro",
           "PDK": "ihp-sg13g2", "STD_CELL_LIBRARY": "sg13g2_stdcell"}
    native = Step.factory.get("KLayout.Antenna")
    # Direct Config.load needs the registered native common variables as well
    # as flow-local declarations. The actual Flow constructor supplies these.
    # Use the native declarations unchanged, then the tested owner's identity.
    native_vars = native.get_all_config_variables()
    variables = {v.name: v for v in native_vars}
    variables.update({v.name: v for v in owner})
    raw_file = tmp_path / "antenna-config.json"
    raw_file.write_text(json.dumps(raw))
    cfg, _ = Config.load(str(raw_file), list(variables.values()), design_dir=str(tmp_path), pdk_root=pdk_root)
    actual, _ = Config.load(str(raw_file), native_vars, design_dir=str(tmp_path), pdk_root=pdk_root)
    assert Path(cfg["KLAYOUT_ANTENNA_RUNSET"]).is_file()
    assert cfg["KLAYOUT_ANTENNA_RUNSET"] == actual["KLAYOUT_ANTENNA_RUNSET"]
    off = {**raw, "KLAYOUT_ANTENNA_RUNSET": None, "ERROR_ON_KLAYOUT_ANTENNA": False}
    off_file = tmp_path / "antenna-disabled.json"
    off_file.write_text(json.dumps(off))
    configured, _ = Config.load(str(off_file), list(variables.values()), design_dir=str(tmp_path), pdk_root=pdk_root)
    assert configured["KLAYOUT_ANTENNA_RUNSET"] is None
    assert configured["ERROR_ON_KLAYOUT_ANTENNA"] is False
