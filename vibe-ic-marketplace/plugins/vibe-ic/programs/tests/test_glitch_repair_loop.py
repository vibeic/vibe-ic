"""The glitch check's violation list drives a repair inside post_route_timing_repair, the rows
up to the check are re-measured, and a pass is adopted only when a victim improved and
nothing the flow checks got worse (glitch_repair_loop.py, flow_engine._run)."""
import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
import glitch_repair_loop as loop
import glitch_noise as glitch

PLUGIN = Path(__file__).resolve().parents[1] / "librelane_plugins" / "librelane_plugin_vibeic"
ROWS = [loop.PRODUCER, "routed_candidate_physical_checks", loop.CHECK]


CURVE = loop.glitch.CONVENTION_LABEL


@pytest.fixture
def upsizing(monkeypatch):
    """The driver and edit search on its own, as it runs once a victim has used both spacing attempts."""
    monkeypatch.setattr(loop, "SPACING_ATTEMPTS", 0)


def report(cases, unresolved=None, unresolved_nets=(), basis=CURVE):
    return {"corners": {"c": {"violation_list": [
                {"net": net, "simulated_v": v, "margin_v": 1.4, "margin_basis": basis} for net, v in cases],
                              "unresolved_list": [{"net": net} for net in unresolved_nets],
                              "not_measured": len(unresolved_nets)}},
            "verdict": {"unresolved_by_reason": unresolved or {}}}


def results(project, cases, *, middle="PASS", setup="PASS", netlist="a", unresolved=None,
            unresolved_nets=(), basis=CURVE):
    # Outside steps/: during a run the row's native folder is the execution's temporary one.
    folder = project / "native_tmp" / loop.CHECK / "vibeic_glitchnoise"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "glitch_noise.json").write_text(json.dumps(report(cases, unresolved, unresolved_nets, basis)))
    return {loop.PRODUCER: {"status": "PASS", "power_netlist_sha256": netlist,
                            "native_metrics": {loop.CHANGED: 1}},
            "routed_candidate_physical_checks": {"status": middle, "metrics": [
                {"metric": "route__drc_errors", "status": middle}]},
            loop.CHECK: {"status": "FAIL" if cases else "PASS",
                         "reports": [str(folder / "command_1.log"), str(folder / "glitch_noise.json")],
                         "metrics": [
                {"metric": "vyges__timing__setup__ws", "status": setup},
                {"metric": loop.GLITCH_METRIC, "status": "FAIL" if cases else "PASS"}]}}


def request(project):
    return json.loads((project / loop.REQUEST_REL).read_text())


def ledger(project):
    return json.loads((project / loop.LEDGER_DIR_REL / "ledger.json").read_text())


def test_excess_is_the_worst_simulated_bump_over_its_margin_per_victim():
    value = loop.excess({"corners": {
        "a": {"violation_list": [{"net": "n", "simulated_v": 1.45, "margin_v": 1.40}]},
        "b": {"violation_list": [{"net": "n", "simulated_v": 1.50, "margin_v": 1.40},
                                 {"net": "m", "simulated_v": None, "margin_v": 1.40}]}}})
    assert value["n"] == pytest.approx(0.10) and value["m"] == math.inf


@pytest.mark.usefixtures("upsizing")
def test_baseline_requests_each_failing_victim_one_rank_up(tmp_path):
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS) is True
    assert request(tmp_path) == {"victims": {"n1": 1}}
    record = ledger(tmp_path)
    assert record["adopted"] == 0 and record["passes"][0]["excess_v"]["n1"] == pytest.approx(0.055)
    assert (tmp_path / record["passes"][0]["report"]).is_file()


def test_clean_baseline_writes_no_request(tmp_path):
    assert loop.after_check(tmp_path, results(tmp_path, []), ROWS) is False
    assert not (tmp_path / loop.REQUEST_REL).exists()


@pytest.mark.usefixtures("upsizing")
def test_improved_pass_is_adopted_and_still_failing_victims_go_one_rank_further(tmp_path):
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.50), ("n2", 1.45)]), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.42)], netlist="b"), ROWS) is True
    assert request(tmp_path) == {"victims": {"n1": 2, "n2": 1}}
    assert ledger(tmp_path)["adopted"] == 1
    assert loop.after_check(tmp_path, results(tmp_path, [], netlist="c"), ROWS) is False
    assert ledger(tmp_path)["adopted"] == 2 and request(tmp_path) == {"victims": {"n1": 2, "n2": 1}}


@pytest.mark.parametrize("worse", [
    {"middle": "FAIL"}, {"setup": "FAIL"}, {"unresolved": {"bound_contradicted": 1}}])
@pytest.mark.usefixtures("upsizing")
def test_a_regression_rejects_the_pass_and_regenerates_the_adopted_design(tmp_path, worse):
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [], netlist="b", **worse), ROWS) is True
    assert request(tmp_path) == {"victims": {}, "final": True}
    assert ledger(tmp_path)["adopted"] == 0
    assert ledger(tmp_path)["passes"][1]["decision"].startswith("not adopted: ")
    # The regeneration pass ends the loop whatever it measures.
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS) is False


@pytest.mark.usefixtures("upsizing")
def test_a_new_or_worse_victim_is_a_regression(tmp_path):
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.50)]), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.42), ("n9", 1.41)],
                                              netlist="b"), ROWS) is True
    assert "victim n9" in ledger(tmp_path)["passes"][1]["decision"]
    assert request(tmp_path)["final"] is True


@pytest.mark.usefixtures("upsizing")
def test_no_improvement_on_the_same_design_tries_buffer_next(tmp_path):
    loop.begin(tmp_path, ROWS)
    assert (tmp_path / loop.glitch_deck_cache.CACHE_REL).is_dir()
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS)
    assert loop.glitch_deck_cache.for_project(tmp_path).read
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS) is True
    assert ledger(tmp_path)["passes"][1]["decision"] == "not adopted: no victim improved"
    trial = {"victim": "n1", "method": "buffer", "target": "n1", "attempt": 1}
    assert request(tmp_path) == {"victims": {}, "edits": [trial], "trial": trial}


@pytest.mark.usefixtures("upsizing")
def test_rejected_batch_tries_the_stopped_victim_on_the_adopted_route(tmp_path):
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.50), ("n2", 1.50)]), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.46), ("n2", 1.52)],
                                              netlist="bad"), ROWS)
    assert request(tmp_path) == {"victims": {"n1": 1}}
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.46), ("n2", 1.50), ("n9", 1.41)],
                                              netlist="still_bad"), ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    trial = {"victim": "n2", "method": "buffer", "target": "n2", "attempt": 1}
    assert request(tmp_path) == {"victims": {}, "edits": [trial], "trial": trial}


@pytest.mark.usefixtures("upsizing")
def test_a_small_improvement_stops_upsizing_and_records_two_attempts_per_method(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "_aggressors", lambda report: {"n1": ["a", "b"]})

    def measurement(bump, netlist):
        value = results(tmp_path, [("n1", bump)], netlist=netlist)
        value[loop.CHECK]["metrics"].append({"metric": "vyges__timing__hold__ws", "status": "PASS"})
        return value

    assert loop.after_check(tmp_path, measurement(1.5, "base"), ROWS)
    assert loop.after_check(tmp_path, measurement(1.495, "upsize"), ROWS)
    actions = []
    for method in ("buffer", "weaken"):
        for attempt in (1, 2):
            selected = request(tmp_path)
            assert selected["victims"] == {"n1": 1}
            assert selected["trial"]["method"] == method and selected["trial"]["attempt"] == attempt
            actions.append((method, selected["trial"]["target"]))
            assert loop.after_check(tmp_path, measurement(1.496, "rejected"), ROWS)
    assert actions[-2:] == [("weaken", "a"), ("weaken", "b")]
    # The edits are used up: upsizing resumes one rank above the adopted rank (main's search).
    assert request(tmp_path) == {"victims": {"n1": 2}}
    # Past the strongest master the design equals the adopted one: not adopted, nothing left to
    # try, and with the design unchanged no regeneration pass is run (main's case).
    assert not loop.after_check(tmp_path, measurement(1.495, "upsize"), ROWS)
    assert request(tmp_path) == {"victims": {"n1": 2}}
    recorded = ledger(tmp_path)
    assert recorded["upsizing_stopped"]["n1"]["previous_v"] == pytest.approx(0.1)
    assert recorded["upsizing_stopped"]["n1"]["current_v"] == pytest.approx(0.095)
    assert len(recorded["blockers"]["n1"]) == 7


def test_a_run_that_reroutes_drops_the_request_and_one_from_the_producer_keeps_it(tmp_path):
    path = tmp_path / loop.REQUEST_REL
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"victims": {"n1": 2}, "final": True}))
    loop.begin(tmp_path, ROWS)
    assert json.loads(path.read_text()) == {"victims": {"n1": 2}}
    loop.begin(tmp_path, ["routing_and_cell_filler", *ROWS])
    assert not path.exists()


def test_a_run_not_starting_at_the_producer_drops_a_request_even_without_the_producer(tmp_path):
    # Review H1: a window that re-derives the route but stops before the producer.
    path = tmp_path / loop.REQUEST_REL
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"victims": {"_0903_": 1}}))
    loop.begin(tmp_path, ["synthesis", "routing_and_cell_filler"])
    assert not path.exists()


@pytest.mark.usefixtures("upsizing")
def test_a_victim_that_turns_unresolved_is_not_improved(tmp_path):
    # Review H2: leaving the violation list for "unresolved" proves nothing.
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.50)], unresolved={"bound_contradicted": 1},
                                       unresolved_nets=["m"]), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [], netlist="b", unresolved={"bound_contradicted": 1},
                                              unresolved_nets=["n1"]), ROWS) is True
    assert ledger(tmp_path)["adopted"] == 0 and request(tmp_path)["final"] is True


def test_a_truncated_unresolved_list_cannot_prove_a_victim_left(tmp_path):
    loop.after_check(tmp_path, results(tmp_path, [("n1", 1.50)]), ROWS)
    record = results(tmp_path, [], netlist="b")
    folder = next((tmp_path / "native_tmp").rglob("glitch_noise.json"))
    data = json.loads(folder.read_text())
    data["corners"]["c"]["not_measured"] = 51  # more unresolved cases than the report lists
    folder.write_text(json.dumps(data))
    loop.after_check(tmp_path, record, ROWS)
    assert ledger(tmp_path)["adopted"] == 0


def test_victims_on_an_unknown_margin_basis_are_not_repaired(tmp_path):
    folder = tmp_path / "steps" / loop.CHECK
    folder.mkdir(parents=True)
    rows = results(tmp_path, [("n1", 0.40)], basis="unstated")
    (folder / "result.json").write_text(json.dumps(rows[loop.CHECK]))
    assert loop.after_check(tmp_path, rows, ROWS) is False
    assert not (tmp_path / loop.REQUEST_REL).exists()
    assert ledger(tmp_path)["passes"][0]["unrepairable"] == {"n1": "unstated"}
    detail = json.loads((folder / "result.json").read_text())["detail"]
    assert "Glitch repair: baseline; not repaired" in detail and rows[loop.CHECK]["status"] == "FAIL"


@pytest.mark.usefixtures("upsizing")
def test_victims_on_the_receiver_liberty_level_are_repaired(tmp_path):
    # The receiver pin's Liberty input_voltage level outranks the PDK curve in judge(); a victim
    # that fails it is a real residual violation and goes to the repair like any other.
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 0.40)], basis="liberty"), ROWS) is True
    assert request(tmp_path) == {"victims": {"n1": 1}}
    assert ledger(tmp_path)["passes"][0]["unrepairable"] == {}


def test_an_exhausted_rank_keeps_the_strongest_master():
    # Review H3: the design stays the adopted one, so no regeneration pass is needed.
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    assert "set rank [llength $stronger]" in text and "GVR_EXHAUSTED" in text


def test_repair_step_reads_the_request_as_tcl_pairs(tmp_path):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic import glitch_repair
    assert glitch_repair.requested_victims(tmp_path) == {}
    path = tmp_path / glitch_repair.REQUEST_REL
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"victims": {"b\\[1\\]": 2, "a": 1, "z": 0}}))
    victims = glitch_repair.requested_victims(tmp_path)
    assert victims == {"b\\[1\\]": 2, "a": 1}
    assert glitch_repair.tcl_pairs(victims) == "{a} 1 {b\\[1\\]} 2"
    assert glitch_repair.REQUEST_REL == loop.REQUEST_REL and glitch_repair.CHANGED == loop.CHANGED


def test_repair_without_a_native_result_cannot_keep_a_previous_edit(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.glitch_repair import GlitchVictimRepair, ResizerStep
    pending = {"victims": {"new": 1}}
    loop._write(tmp_path / loop.REQUEST_REL, {**pending, "applied": {"victims": {"old": 1}, "edits": []}})
    monkeypatch.setattr(GlitchVictimRepair, "config", {"DESIGN_DIR": tmp_path}, raising=False)
    monkeypatch.setattr(GlitchVictimRepair, "extract_env", lambda self, kw: (kw, {}))
    monkeypatch.setattr(ResizerStep, "run", lambda self, state, **kw: ({}, {}))
    GlitchVictimRepair.run(object.__new__(GlitchVictimRepair), None)
    assert request(tmp_path) == pending


def test_repair_uses_the_native_resizer_legalizer_and_scoped_reroute():
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    assert "sta::find_equiv_cells" in text and "swapMaster" in text and "vic_pnr_excluded" in text
    assert "openroad/common/dpl.tcl" in text and "vic_scoped_unroute" in text
    assert "scoped_unroute.tcl" in (PLUGIN / "postroute_sizing.tcl").read_text()
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == loop.PRODUCER)
    order = row["tool"]["steps"]
    repair = ["Vibeic.GlitchVictimRepair", "Vibeic.GlobalRoutingAfterGlitchRepair",
              "Vibeic.DetailedRoutingAfterGlitchRepair", "Vibeic.FillInsertionAfterGlitchRepair",
              "Vibeic.RCXAfterGlitchRepair"]
    start = order.index(repair[0])
    assert order[start:start + len(repair)] == repair
    assert order.index("Vibeic.RCXAfterRuleRepair") < start < order.index("OpenROAD.STAPostPNR")
    assert {"metric": loop.CHANGED, "steps": repair[1:]} in row["tool"]["skip_when_unchanged"]
    assert "librelane_plugins.librelane_plugin_vibeic.glitch_repair" in row["tool"]["imports"]


# ------------------------------------------------------------------ engine
PRODUCER_SCRIPT = """
import json, pathlib, sys
step, project = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
with (project / "producer_runs.txt").open("a") as log:
    log.write("run\\n")
request = project / "work/flow/glitch_repair_request.json"
victims = json.loads(request.read_text())["victims"] if request.is_file() else {}
(step / "metrics.json").write_text(json.dumps({"errors": 0, "vibeic__glitch_repair__changed": int(bool(victims))}))
"""
MIDDLE_SCRIPT = """
import json, pathlib, sys
step, project, breaks = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3] == "1"
request = project / "work/flow/glitch_repair_request.json"
victims = json.loads(request.read_text())["victims"] if request.is_file() else {}
(step / "metrics.json").write_text(json.dumps({"errors": int(breaks and bool(victims))}))
"""
CHECK_SCRIPT = """
import json, pathlib, sys
step, project = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
request = project / "work/flow/glitch_repair_request.json"
rank = (json.loads(request.read_text())["victims"] if request.is_file() else {}).get("_0903_", 0)
cases = [] if rank else [{"net": "_0903_", "simulated_v": 1.454951, "margin_v": 1.4025,
                          "margin_basis": "noise margin from the PDK cell's DC transfer curve (convention)"}]
(step / "glitch_noise.json").write_text(json.dumps({"corners": {"c": {"violation_list": cases}},
                                                    "verdict": {"unresolved_by_reason": {}},
                                                    "metrics": {"errors": len(cases)}}))
"""


def script_row(tmp_path, name, source, *extra):
    script = tmp_path.parent / f"{tmp_path.name}-{name}.py"
    script.write_text(source)
    return {"name": name, "title": name, "when": "always", "legacy_id": {},
            "tool": {"kind": "command", "command": [sys.executable, str(script), "{step}", "{project}", *extra]},
            "checks": [{"metric": "errors", "operator": "<=", "limit": 0,
                        "source": {"file": "test tool limit", "line": 1}}]}


@pytest.mark.parametrize("breaks", [False, True])
@pytest.mark.usefixtures("upsizing")
def test_engine_repairs_remeasures_and_adopts_only_what_got_no_worse(tmp_path, monkeypatch, breaks):
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    restored = []
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: restored.append(path.name))
    routing = script_row(tmp_path, "routing_and_cell_filler",
                         "import pathlib,sys; pathlib.Path(sys.argv[1], 'state_out.json').write_text('{}')")
    rows = [routing, script_row(tmp_path, loop.PRODUCER, PRODUCER_SCRIPT),
            script_row(tmp_path, "routed_candidate_physical_checks", MIDDLE_SCRIPT, str(int(breaks))),
            {**(check := script_row(tmp_path, loop.CHECK, CHECK_SCRIPT)),
             "tool": {**check["tool"], "report": "glitch_noise.json"}}, script_row(tmp_path, "later",
                                                                  "import json,pathlib,sys; pathlib.Path(sys.argv[1], 'metrics.json').write_text(json.dumps({'errors': 0}))")]
    route = {"entry_step": rows[0]["name"], "verify_through": rows[-1]["name"],
             "delivery_target": "rtl", "input_contract": "original"}
    summary = engine.run(tmp_path, table={"steps": rows}, route=route)
    status = {row["name"]: row["status"] for row in summary["steps"]}
    passes = ledger(tmp_path)["passes"]
    runs = (tmp_path / "producer_runs.txt").read_text().count("run")
    assert restored == ["routing_and_cell_filler"] * (runs - 1)
    assert summary["run"] == len(rows) and status["later"] == "PASS"
    if not breaks:
        assert runs == 2 and ledger(tmp_path)["adopted"] == 1
        assert status[loop.CHECK] == "PASS" and status["routed_candidate_physical_checks"] == "PASS"
        assert passes[0]["excess_v"]["_0903_"] == pytest.approx(0.052451)
        assert passes[1]["excess_v"] == {}
    else:
        # The repair removed the violation but broke a passing row: the adopted (unrepaired)
        # design is regenerated and the residual violation stays the check's FAIL.
        assert runs == 3 and ledger(tmp_path)["adopted"] == 0
        assert status[loop.CHECK] == "FAIL" and status["routed_candidate_physical_checks"] == "PASS"
        assert passes[1]["decision"].startswith("not adopted: routed_candidate_physical_checks")
        assert passes[2]["final"] is True


def test_repair_finds_an_escaped_victim_by_its_opendb_name(tmp_path):
    """The report gives the SPEF name (u_core\\.memory_adapter\\.bsel\\[1\\]); OpenDB stores the escaped
    Verilog name with only its brackets escaped (as probed on a sky130 chip)."""
    import shutil
    import subprocess
    tclsh = shutil.which("tclsh") or shutil.which("tclsh8.6")
    if tclsh is None:
        pytest.skip("no tclsh")
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    start = text.index("proc vic_find_net")
    proc = text[start:text.index("\n}\n", start) + 3]
    script = tmp_path / "t.tcl"
    script.write_text(
        'set odb {}\nforeach n {} {}\n'
        'lappend odb {u_core.memory_adapter.bsel\\[1\\]}\nlappend odb plain_net\n'
        'lappend odb {bus\\[3\\]}\nlappend odb {flat[2]}\n'
        'namespace eval blk {}\n'
        'proc blk::findNet {name} { if {$name in $::odb} { return "NET:$name" } ; return NULL }\n'
        'proc block {method args} { return [blk::$method {*}$args] }\n'
        'set ::block block\n' + proc +
        'foreach n [list {u_core\\.memory_adapter\\.bsel\\[1\\]} plain_net {bus\\[3\\]} {flat\\[2\\]} {missing\\.x}] '
        '{ puts [vic_find_net $n] }\n')
    out = subprocess.run([tclsh, str(script)], capture_output=True, text=True, check=True).stdout.split()
    assert out == ["NET:u_core.memory_adapter.bsel\\[1\\]", "NET:plain_net", "NET:bus\\[3\\]", "NET:flat[2]", "NULL"]


def test_a_repeater_takes_escaped_bus_loads_and_never_a_diode(tmp_path):
    """get_pins lost the loads of instances with an escaped bus index, and the farthest load may be an antenna diode."""
    import shutil
    import subprocess
    tclsh = shutil.which("tclsh") or shutil.which("tclsh8.6")
    if tclsh is None:
        pytest.skip("no tclsh")

    def proc(name, file):
        text = (PLUGIN / file).read_text()
        start = text.index(f"proc {name} ")
        return text[start:text.index("\n}\n", start) + 3]
    script = tmp_path / "t.tcl"
    script.write_text(
        'set ::env(SYNTH_BUFFER_CELL) buf_2/A/X\nset ::env(DIODE_CELL) diode_2/DIODE\n'
        '# instance: name master type x pin\n'
        'set ::cells {drv {buf_1 CORE 0 X} {u.r\\[3\\]} {nand CORE 50 A} ant {diode_2 CORE 90 DIODE} '
        'ant2 {other CORE_ANTENNACELL 95 D}}\n'
        'proc obj {kind name method args} { lassign [dict get $::cells $name] master type x pin\n'
        '  switch $method { getMaster - getMTerm - getInst { return [list obj $method $name] }\n'
        '    getIoType { return [expr {$name in {drv b} ? "OUTPUT" : "INPUT"}] } isDoNotTouch { return 0 }\n'
        '    getLocation { return [list $x 0] } getType { return $type } getNet { return new }\n'
        '    getName { return [expr {$kind eq "getMaster" ? $master : $kind eq "getMTerm" ? $pin : $name}] } } }\n'
        'proc new {method args} { return [lmap n $::after { list obj iterm $n }] }\n'
        'proc db {method args} { return [expr {[lindex $args 0] in {buf_2 buf_8} ? [lindex $args 0] : "NULL"}] }\n'
        'proc net {method args} { if {$method eq "getName"} { return n }\n'
        '  return [lmap n [dict keys $::cells] { list obj iterm $n }] }\n'
        'proc block {method args} { return NULL }\nset ::block block\n'
        'proc vic_say {line} { puts $line }\nnamespace eval ord {proc dbu_to_microns {x} {return $x}; proc get_db {} {return db}}\n'
        'namespace eval sta {proc find_net {n} {return $n}\n'
        '  proc find_pin {p} {return [expr {$p in $::known ? "PIN:$p" : "NULL"}]}}\n'
        'proc insert_buffer {args} { puts "INSERT [dict get $args -load_pins] [dict get $args -buffer_cell]"; dict set ::cells b [list [dict get $args -buffer_cell] CORE 25 X] }\n'
        # every object is a command prefix here, so let Tcl expand it
        'proc unknown {args} { uplevel 1 [list {*}[lindex $args 0] {*}[lrange $args 1 end]] }\n'
        + proc("vic_exact_pins", "bounded_drive_strength.tcl") + proc("vic_is_diode", "bounded_drive_strength.tcl")
        + proc("vic_drive_family", "bounded_drive_strength.tcl") + proc("vic_buffer_victim", "glitch_repair.tcl") +
        'proc vic_free_site {args} { return {} }\nset ::env(VIBEIC_GVR_AVOID) {}\n'
        'set clean $::cells\n'
        'foreach {known attempt after} [list [list {u.r\\[3\\]/A}] 2 [list b {u.r\\[3\\]}] '
        '[list {u.r\\[3\\]/A}] 12 [list b {u.r\\[3\\]}] [list {u.r\\[3\\]/A}] 2 [list b {u.r\\[3\\]} ant] '
        '{} 2 {}] {\n  set ::cells $clean; set ::known $known; set ::after $after\n'
        '  puts [catch {vic_buffer_victim net {obj inst drv} $attempt 1} r]:$r }\n')
    out = subprocess.run([tclsh, str(script)], capture_output=True, text=True, check=True).stdout.splitlines()
    pin = "u.r\\[3\\]/A"
    assert out == [f"INSERT {{PIN:{pin}}} buf_2", "0:1", f"INSERT {{PIN:{pin}}} buf_8", "0:1",
                   f"INSERT {{PIN:{pin}}} buf_2",
                   f"1:the new buffer is buf_2 driving {{{pin}}} ant/DIODE, asked for buf_2 driving {{{pin}}}",
                   f"GVR_REFUSED buffer: no pin {pin}", "0:0"]


def test_the_windows_to_avoid_reach_the_native_edit(tmp_path, monkeypatch):
    """A request passes begin() before the repair reads it; 1.53.90 lost `avoid` there."""
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.glitch_repair import GlitchVictimRepair, ResizerStep
    loop._write(tmp_path / loop.REQUEST_REL, {
        "victims": {}, "edits": [{"method": "buffer", "target": "n", "attempt": 1}], "keep_route": True,
        "avoid": [[250, 450, 350, 500]]})
    loop.begin(tmp_path, ROWS)
    seen = {}
    monkeypatch.setattr(GlitchVictimRepair, "config", {"DESIGN_DIR": tmp_path}, raising=False)
    monkeypatch.setattr(GlitchVictimRepair, "extract_env", lambda self, kw: (kw, {}))
    monkeypatch.setattr(ResizerStep, "run", lambda self, state, env, **kw: seen.update(env) or ({}, {}))
    GlitchVictimRepair.run(object.__new__(GlitchVictimRepair), None)
    assert seen["VIBEIC_GVR_AVOID"] == "250.0 450.0 350.0 500.0" and request(tmp_path)["avoid"]


@pytest.mark.parametrize("step", ("GlobalRoutingAfterGlitchRepair", "GlobalRoutingAfterRuleRepair"))
@pytest.mark.parametrize("windows", ([], [[250, 450, 350, 500]]))
def test_reopened_nets_are_routed_around_the_windows_to_avoid(tmp_path, monkeypatch, windows, step):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic import glitch_repair, postroute_sizing
    GlobalRouting = glitch_repair.GlobalRouting
    routing = getattr(postroute_sizing if step.endswith("RuleRepair") else glitch_repair, step)
    loop._write(tmp_path / loop.REQUEST_REL, {"victims": {}, "avoid": windows})
    (tmp_path / "log").write_text("")
    seen = {}
    monkeypatch.setattr(routing, "config", {"DESIGN_DIR": tmp_path}, raising=False)
    monkeypatch.setattr(routing, "extract_env", lambda self, kw: (kw, {}))
    monkeypatch.setattr(routing, "get_log_path", lambda self: tmp_path / "log")
    monkeypatch.setattr(GlobalRouting, "run", lambda self, state, **kw: seen.update(
        kw.get("env") or {}, script=Path(self.get_script_path()).name) or ({}, {}))
    routing.run(object.__new__(routing), None)
    assert seen == ({"VIBEIC_GVR_AVOID": "250.0 450.0 350.0 500.0", "script": "glitch_repair_grt.tcl"}
                    if windows else {"script": "grt.tcl"})


def test_a_repeater_takes_the_nearest_free_site_outside_the_crowded_window(tmp_path):
    import shutil
    import subprocess
    tclsh = shutil.which("tclsh") or shutil.which("tclsh8.6")
    if tclsh is None:
        pytest.skip("no tclsh")
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    start = text.index("proc vic_free_site ")
    script = tmp_path / "t.tcl"
    script.write_text(
        "namespace eval ord {proc get_db {} {return db}; proc microns_to_dbu {x} {return [expr {int($x * 1000)}]}}\n"
        "proc db {args} {return cell}\nproc cell {method} {return [expr {$method eq {getWidth} ? 400 : 2720}]}\n"
        + text[start:text.index("\n}\n", start) + 3] +
        "set free {narrow {5000 0 300 2720} near {6000 0 500 2720} far {9000 0 400 2720}}\n"
        "foreach avoid {{} {5 0 6.1 3} {0 0 50 50}} {\n  set ::vic_sites $free; set ::env(VIBEIC_GVR_AVOID) $avoid\n"
        "  puts [list [vic_free_site buf 10000 0] [dict size $::vic_sites]] }\n")
    out = subprocess.run([tclsh, str(script)], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out == ["{6000 0} 2", "{9000 0} 2", "{} 3"]


def test_a_stalled_route_names_its_fullest_window():
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.glitch_repair import hotspot
    box = "violation type: Short\n\tsrcs: net:a net:b\n\tbbox = ({}, 466.9) - (262.5, 467.0) on Layer met1\n"
    assert hotspot("".join(box.format(x) for x in (262.3, 299.9, 310.0))) == (
        "GVR: 2 of 3 violations lie in the window [250, 450, 300, 500] um")
    assert hotspot("") == ""


def test_the_zero_threshold_shadow_report_is_not_the_row_report(tmp_path):
    pytest.importorskip("librelane")
    from flow_ic_checks import SHADOW_RCX_ZERO_REPORT

    row = tmp_path / "row"
    (row / "rcx_zero_glitch").mkdir(parents=True)
    (row / "glitch_noise.json").write_text(json.dumps({"corners": {"c": {"violation_list": []}}}))
    (row / "rcx_zero_glitch" / SHADOW_RCX_ZERO_REPORT).write_text(json.dumps({"corners": {"c": {
        "violation_list": [{"net": "shadow_only", "simulated_v": 0.9, "margin_v": 0.5}]}}}))
    reports = [str(path) for path in row.rglob("*") if path.is_file()]
    assert reports[-1].endswith(SHADOW_RCX_ZERO_REPORT)
    measured = loop.measure(tmp_path, {loop.CHECK: {"reports": reports}}, [], {})
    assert measured["excess_v"] == {}


@pytest.mark.usefixtures("upsizing")
def test_upsizing_resumes_after_the_edits_and_reaches_mains_repair(tmp_path):
    """Review B1 (b1-regress-repro.py): excess by rank r0 .100, r1 .095, r2 .050, r3 none; the edits
    do not help. Main reaches PASS at rank 3; so must the escalation, after its edit trials."""
    table = {0: 0.100, 1: 0.095, 2: 0.05, 3: None}
    sequence = []
    loop.begin(tmp_path, ROWS)
    while True:
        path = tmp_path / loop.REQUEST_REL
        selected = json.loads(path.read_text()) if path.is_file() else {}
        rank, edits = (selected.get("victims") or {}).get("n1", 0), selected.get("edits") or []
        excess = table[min(rank, 3)]
        if edits and excess is not None:
            excess += 0.001
        cases = [] if excess is None else [("n1", 1.4 + excess)]
        sequence.append((rank, [edit["method"] for edit in edits]))
        if not loop.after_check(tmp_path, results(tmp_path, cases, netlist=f"r{rank}e{len(edits)}"), ROWS):
            break
    assert sequence[-2:] == [(2, []), (3, [])]
    recorded = ledger(tmp_path)
    assert recorded["passes"][recorded["adopted"]]["excess_v"] == {}
    assert "blockers" not in recorded


@pytest.mark.usefixtures("upsizing")
def test_a_pass_with_a_failed_edit_command_is_never_adopted(tmp_path):
    """Review B2: a native edit command error is no change for that trial; even if the measurement
    improved, the pass is rejected and the adopted request is replayed."""
    loop.begin(tmp_path, ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.5)], netlist="base"), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.495)], netlist="upsize"), ROWS)
    trial = request(tmp_path)
    assert trial["trial"]["method"] == "buffer"
    failed = results(tmp_path, [("n1", 1.45)], netlist="partial")
    failed[loop.PRODUCER]["native_metrics"][loop.EDIT_ERRORS] = 1
    assert loop.after_check(tmp_path, failed, ROWS)
    recorded = ledger(tmp_path)
    assert recorded["adopted"] == 1
    assert "native edit command(s) failed" in recorded["passes"][-1]["decision"]
    assert request(tmp_path)["victims"] == {"n1": 1}


@pytest.mark.usefixtures("upsizing")
def test_a_trial_with_no_measurement_regenerates_the_adopted_design(tmp_path):
    loop.begin(tmp_path, ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.5)], netlist="base"), ROWS)
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.3)], netlist="upsize"), ROWS)
    broken = results(tmp_path, [("n1", 1.2)], netlist="broken")
    broken[loop.CHECK]["reports"] = []
    assert loop.after_check(tmp_path, broken, ROWS)
    assert request(tmp_path) == {"victims": {"n1": 1}, "final": True}
    # The regeneration itself leaves no measurement either: the loop ends.
    assert not loop.after_check(tmp_path, broken, ROWS)


@pytest.mark.usefixtures("upsizing")
def test_a_victim_that_only_improves_at_a_later_rank_is_still_repaired_as_main_does(tmp_path):
    """Several victims at once (review fuzz case 37): n0 gains nothing until rank 4, while n1 and
    n2 improve. Main's batches carry n0 along to rank 4 and end PASS; the escalation stops n0 after
    one flat rank, so before ending FAIL it replays main's own search from the baseline."""
    curves = {"n0": [0.12, 0.12, 0.12, 0.12, 0.0], "n1": [0.1, 0.05, 0.03, 0.0, 0.0],
              "n2": [0.12, 0.0, 0.0, 0.0, 0.0]}
    loop.begin(tmp_path, ROWS)
    passes = 0
    while True:
        path = tmp_path / loop.REQUEST_REL
        selected = json.loads(path.read_text()) if path.is_file() else {}
        victims, edits = selected.get("victims") or {}, selected.get("edits") or []
        cases = []
        for net, curve in curves.items():
            excess = curve[min(int(victims.get(net, 0)), 4)]
            if excess > 0:
                cases.append((net, 1.4 + excess + (0.001 if edits else 0.0)))
        netlist = json.dumps([sorted(victims.items()), edits])
        passes += 1
        assert passes < 60
        if not loop.after_check(tmp_path, results(tmp_path, cases, netlist=netlist), ROWS):
            break
    recorded = ledger(tmp_path)
    adopted = recorded["passes"][recorded["adopted"]]
    assert adopted["excess_v"] == {}
    assert recorded["passes"][-1] is not None and recorded["passes"][-1]["excess_v"] == {}
    assert any(item["main_order"] for item in recorded["passes"])


# ------------------------------------------------ a window that starts at the check
@pytest.mark.usefixtures("upsizing")
def test_a_check_run_without_the_producer_leaves_the_rank_one_request_for_a_run_from_the_producer(tmp_path):
    # Re-entry at the check (or the sharded merge): the loop cannot re-run the producer, so the failed victims
    # must still reach Vibeic.GlitchVictimRepair through the request a run starting at the producer keeps.
    row = results(tmp_path, [("net967", 0.495536), ("_core_port_3\\[4\\]", 0.394668)])
    assert loop.request_for_reentry(tmp_path, {loop.CHECK: row[loop.CHECK]}, [loop.CHECK]) is True
    assert request(tmp_path) == {"victims": {"_core_port_3\\[4\\]": 1, "net967": 1}}
    loop.begin(tmp_path, ROWS)
    assert request(tmp_path) == {"victims": {"_core_port_3\\[4\\]": 1, "net967": 1}}


@pytest.mark.usefixtures("upsizing")
def test_sharded_check_advances_only_consumed_ranks_and_keeps_ordered_edits(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path))
    edits = [{"victim": net, "method": "buffer", "target": net, "attempt": 1} for net in ("z", "a")]
    applied = {"victims": {"z": 2, "a": 1}, "edits": edits}
    loop._write(tmp_path / loop.REQUEST_REL, {"applied": applied})
    row = results(tmp_path, [("new", 1.5), ("z", 1.5)])
    for _ in range(2):
        assert loop.request_for_reentry(tmp_path, row, [loop.CHECK])
        assert request(tmp_path) == {"applied": applied, "victims": {"z": 3, "a": 1, "new": 1}, "edits": edits}
    assert not loop.request_for_reentry(tmp_path, results(tmp_path, [], unresolved={"deck_incomplete": 1}),
                                         [loop.CHECK])
    assert request(tmp_path) == {"applied": applied}
    loop.begin(tmp_path, [loop.PRODUCER])
    assert request(tmp_path) == {}


def test_interrupted_request_update_leaves_the_previous_commands_intact(tmp_path, monkeypatch):
    path = tmp_path / loop.REQUEST_REL
    pending = {"victims": {"n": 2}}
    loop._write(path, {**pending, "applied": {"victims": {"n": 1}, "edits": []}})
    previous = path.read_bytes()
    open_file = Path.open

    def interrupt(target, mode="r", *args, **kwargs):
        stream = open_file(target, mode, *args, **kwargs)
        if target.parent == path.parent and "w" in mode:
            stream.close()
            raise KeyboardInterrupt
        return stream

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", interrupt)
        with pytest.raises(KeyboardInterrupt):
            loop.begin(tmp_path, [loop.PRODUCER])
    assert path.read_bytes() == previous
    loop.begin(tmp_path, [loop.PRODUCER])
    assert request(tmp_path) == pending
    monkeypatch.setattr(Path, "open", interrupt)
    loop.begin(tmp_path, [loop.PRODUCER])  # Already normalized. No write is needed.


@pytest.mark.usefixtures("upsizing")
def test_unpublished_or_rerouted_work_cannot_supply_a_sharded_check(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path))
    path = tmp_path / loop.REQUEST_REL
    for window in (["routing_and_cell_filler"], [loop.CHECK], ["candidate_parasitic_extraction"]):
        loop._write(path, {"victims": {"pending": 1}, "applied": {"victims": {"old": 2}, "edits": []}})
        loop.begin(tmp_path, window)
        assert not path.exists()
        assert loop.request_for_reentry(tmp_path, results(tmp_path, [("pending", 1.5)]), [loop.CHECK])
        assert request(tmp_path) == {"victims": {"pending": 1}}


def test_no_reentry_request_for_a_clean_check_a_window_with_the_producer_or_an_unrepairable_margin(tmp_path):
    clean = results(tmp_path, [])
    assert loop.request_for_reentry(tmp_path, {loop.CHECK: clean[loop.CHECK]}, [loop.CHECK]) is False
    failing = results(tmp_path, [("n1", 1.455)])
    assert loop.request_for_reentry(tmp_path, failing, ROWS) is False
    other = results(tmp_path, [("n1", 1.455)], basis="a margin judge() does not decide on")
    assert loop.request_for_reentry(tmp_path, {loop.CHECK: other[loop.CHECK]}, [loop.CHECK]) is False
    assert not (tmp_path / loop.REQUEST_REL).exists()


@pytest.mark.usefixtures("upsizing")
def test_engine_run_of_the_check_alone_writes_the_request_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    check = script_row(tmp_path, loop.CHECK, CHECK_SCRIPT)
    rows = [{**check, "tool": {**check["tool"], "report": "glitch_noise.json"}}]
    route = {"entry_step": loop.CHECK, "verify_through": loop.CHECK, "delivery_target": "rtl", "input_contract": "original"}
    summary = engine.run(tmp_path, table={"steps": rows}, route=route)
    assert request(tmp_path) == {"victims": {"_0903_": 1}}
    detail = json.loads((tmp_path / "steps" / loop.CHECK / "result.json").read_text())["detail"]
    assert "re-enter from post_route_timing_repair" in detail and summary["run"] == 1


# ------------------------------------------------------- guard-band victims
def with_guard_band(project, nets, *, unresolved_count=0, basis="liberty"):
    path = project / "native_tmp" / loop.CHECK / "vibeic_glitchnoise" / "glitch_noise.json"
    data = json.loads(path.read_text())
    corner = data["corners"]["c"]
    corner["guard_band_list"] = [{"net": net, "state": "high", "margin_v": 0.39, "margin_basis": basis} for net in nets]
    corner["not_measured"] = unresolved_count
    path.write_text(json.dumps(data))


def test_summary_lists_every_guard_band_case_beyond_the_capped_unresolved_list():
    def case(net, reason):
        return {"net": net, "state": "high", "scope": "core", "driver": "d", "peak_v": 0.5, "bound_v": 1.9,
                "margin_v": 0.39, "margin_basis": "liberty", "verdict": "NOT_MEASURED", "reason": reason,
                "verdict_basis": "", "holding_ohm": 1.0, "holding_basis": "", "wire_ohm": 1.0, "total_f": 1.0,
                "aggressors": [], "receivers": []}
    cases = [case(f"n{i}", "no_deck") for i in range(60)] + [case("g1", "distributed_guard_band"),
                                                              case("g2", "distributed_guard_band")]
    report = glitch.summary(cases, 1.95)
    assert len(report["unresolved_list"]) == 50
    assert [c["net"] for c in report["guard_band_list"]] == ["g1", "g2"]


def test_a_guard_band_victim_is_listed_at_zero_excess_and_a_fail_keeps_its_own():
    value = loop.excess({"corners": {"a": {"violation_list": [{"net": "f", "simulated_v": 0.5, "margin_v": 0.39}],
                                           "guard_band_list": [{"net": "g"}, {"net": "f"}]}}})
    assert value["g"] == 0.0 and value["f"] == pytest.approx(0.11)


@pytest.mark.usefixtures("upsizing")
def test_baseline_requests_guard_band_victims_one_rank_up_without_any_fail(tmp_path):
    row = results(tmp_path, [])
    with_guard_band(tmp_path, ["g1", "g2"])
    assert loop.after_check(tmp_path, row, ROWS) is True
    assert request(tmp_path) == {"victims": {"g1": 1, "g2": 1}}
    assert ledger(tmp_path)["passes"][0]["decision"] == "baseline; repair the failing victims"


@pytest.mark.usefixtures("upsizing")
def test_guard_band_without_a_stronger_master_tries_buffer_on_the_adopted_route(tmp_path):
    row = results(tmp_path, [], unresolved={"distributed_guard_band": 1}, unresolved_nets=["g"])
    row[loop.CHECK]["status"] = row[loop.CHECK]["metrics"][-1]["status"] = "NOT_MEASURED"
    row[loop.PRODUCER]["native_metrics"][loop.CHANGED] = 0
    with_guard_band(tmp_path, ["g"], unresolved_count=1)
    assert loop.after_check(tmp_path, row, ROWS)
    assert request(tmp_path) == {"victims": {"g": 1}}
    assert loop.after_check(tmp_path, row, ROWS)
    trial = {"victim": "g", "method": "buffer", "target": "g", "attempt": 1}
    assert request(tmp_path) == {"victims": {}, "edits": [trial], "trial": trial}
    assert ledger(tmp_path)["adopted"] == 0
    assert not loop.after_check(tmp_path, results(tmp_path, [], netlist="buffered"), ROWS)
    assert ledger(tmp_path)["adopted"] == 2


@pytest.mark.usefixtures("upsizing")
def test_rejected_mixed_batch_tries_the_guard_only_subset_before_a_buffer(tmp_path):
    violation = [("f", 1.50)]
    mixed = results(tmp_path, violation, unresolved={"distributed_guard_band": 1}, unresolved_nets=["g"])
    with_guard_band(tmp_path, ["g"], unresolved_count=1)
    assert loop.after_check(tmp_path, mixed, ROWS)
    assert request(tmp_path) == {"victims": {"f": 1, "g": 1}}
    assert loop.after_check(tmp_path, mixed, ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    assert request(tmp_path) == {"victims": {"g": 1}}
    # Only the subset clears the guard band. The original violation remains.
    assert loop.after_check(tmp_path, results(tmp_path, violation, netlist="subset"), ROWS)
    assert ledger(tmp_path)["adopted"] == 2
    assert request(tmp_path)["victims"] == {"g": 1}
    assert request(tmp_path)["trial"]["victim"] == "f"


@pytest.mark.usefixtures("upsizing")
def test_joint_upsize_in_main_order_precedes_stalled_guard_edits(tmp_path):
    # A small gain stops f. Raising g alone clears f, then stalls in the guard band.
    for violations, ranks in [([("f", 1.50)], (1, 1)), ([("f", 1.496)], (1, 2)),
                              ([], (1, 3)), ([], (2, 2))]:
        row = results(tmp_path, violations, unresolved={"distributed_guard_band": 1}, unresolved_nets=["g"])
        with_guard_band(tmp_path, ["g"], unresolved_count=1)
        if not violations:
            row[loop.CHECK]["status"] = "NOT_MEASURED"
        assert loop.after_check(tmp_path, row, ROWS)
        assert request(tmp_path)["victims"] == dict(zip(("f", "g"), ranks))
        assert "trial" not in request(tmp_path)
    assert request(tmp_path)["main_order"]
    assert not loop.after_check(tmp_path, results(tmp_path, []), ROWS)
    assert ledger(tmp_path)["adopted"] == 4


@pytest.mark.parametrize("refusal", ["missing_report", "setup", "hold"])
@pytest.mark.usefixtures("upsizing")
def test_guard_buffer_needs_a_report_and_preserved_timing(tmp_path, refusal):
    row = results(tmp_path, [], unresolved={"distributed_guard_band": 1}, unresolved_nets=["g"])
    with_guard_band(tmp_path, ["g"], unresolved_count=1)
    row[loop.CHECK]["status"] = "NOT_MEASURED"
    hold = {"metric": "vyges__timing__hold__ws", "status": "PASS"}
    row[loop.CHECK]["metrics"].append(hold)
    assert loop.after_check(tmp_path, row, ROWS)
    assert loop.after_check(tmp_path, row, ROWS)
    assert request(tmp_path)["trial"]["method"] == "buffer"
    edited = results(tmp_path, [], setup="FAIL" if refusal == "setup" else "PASS")
    edited[loop.CHECK]["metrics"].append({**hold, "status": "FAIL" if refusal == "hold" else "PASS"})
    if refusal == "missing_report":
        edited[loop.CHECK]["reports"] = []
    assert loop.after_check(tmp_path, edited, ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    if refusal == "missing_report":
        assert request(tmp_path) == {"victims": {}, "final": True}


@pytest.mark.usefixtures("upsizing")
def test_a_guard_band_victim_that_leaves_the_list_is_adopted_although_other_cases_stay_unresolved(tmp_path):
    first = results(tmp_path, [])
    with_guard_band(tmp_path, ["g1", "g2"], unresolved_count=2088)
    loop.after_check(tmp_path, first, ROWS)
    second = results(tmp_path, [])
    with_guard_band(tmp_path, ["g2"], unresolved_count=2088)
    assert loop.after_check(tmp_path, second, ROWS) is True
    assert ledger(tmp_path)["adopted"] == 1 and "improved ['g1']" in ledger(tmp_path)["passes"][1]["decision"]
    assert request(tmp_path) == {"victims": {"g1": 1, "g2": 2}}


def test_a_guard_band_victim_that_becomes_a_fail_is_a_regression(tmp_path):
    first = results(tmp_path, [])
    with_guard_band(tmp_path, ["g1"])
    loop.after_check(tmp_path, first, ROWS)
    loop.after_check(tmp_path, results(tmp_path, [("g1", 1.45)]), ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    assert ledger(tmp_path)["passes"][1]["decision"].startswith("not adopted: victim g1")


def test_guard_band_victims_on_an_unknown_margin_are_not_repaired(tmp_path):
    row = results(tmp_path, [])
    with_guard_band(tmp_path, ["g1"], basis="a margin judge() does not decide on")
    assert loop.after_check(tmp_path, row, ROWS) is False
    assert not (tmp_path / loop.REQUEST_REL).exists()


@pytest.mark.usefixtures("upsizing")
def test_the_reentry_request_includes_guard_band_victims(tmp_path):
    row = results(tmp_path, [("f", 0.5)])
    with_guard_band(tmp_path, ["g1"])
    assert loop.request_for_reentry(tmp_path, {loop.CHECK: row[loop.CHECK]}, [loop.CHECK]) is True
    assert request(tmp_path) == {"victims": {"f": 1, "g1": 1}}


@pytest.mark.parametrize("reentry", [False, True])
def test_every_victim_asks_for_one_track_before_any_upsize(tmp_path, reentry):
    data = results(tmp_path, [("a", 1.6), ("b", 1.5), ("core", 1.7)])
    path = Path(data[loop.CHECK]["reports"][-1])
    doc = json.loads(path.read_text())
    corner = doc["corners"]["c"]
    corner["input_drivers"] = {net: {"source": "librelane_pdk_default", "cell": "inv", "pin": "Y"}
                               for net in ("a", "b")}
    corner["violation_list"][0]["margin_basis"] = "macro_internal_receiver"
    loop._write(path, doc)
    if reentry:
        assert loop.request_for_reentry(tmp_path, data, [loop.CHECK])
    else:
        assert loop.after_check(tmp_path, data, ROWS)
    edits = [{"victim": net, "target": net, "method": "spacing", "attempt": 1}
             for net in ("a", "b", "core")]
    assert request(tmp_path) == {"victims": {}, "edits": edits}


@pytest.mark.parametrize("held_by", ["port", "pad"])
def test_spacing_only_search_never_replays_port_or_pad_as_cell(tmp_path, held_by):
    data = results(tmp_path, [("a", 1.6)])
    path = Path(data[loop.CHECK]["reports"][-1])
    doc = json.loads(path.read_text())
    doc["corners"]["c"].update({"input_drivers": {"a": {"cell": "inv", "pin": "Y"}}} if held_by == "port" else
                              {"pad_driven_nets": ["a"]})
    loop._write(path, doc)
    assert loop.after_check(tmp_path, data, ROWS)
    for rank in (1, 2):
        assert request(tmp_path) == {"victims": {}, "edits": [
            {"victim": "a", "target": "a", "method": "spacing", "attempt": rank}]}
        assert loop.after_check(tmp_path, data, ROWS)
    assert request(tmp_path) == {"victims": {}, "final": True}


def test_only_single_input_can_bypass_cell_check_for_spacing(tmp_path):
    import subprocess
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    start = text.index("proc vic_port_source")
    script = tmp_path / "ports.tcl"
    script.write_text(text[start:text.index("\n}\n", start) + 3] + """
proc net {method} {return $::terms($method)}
proc input {method} {return INPUT}
proc output {method} {return OUTPUT}
proc bidir {method} {return INOUT}
proc sink {method} {return input}
proc source_cell {method} {return output}
foreach {ports pins} {{input} sink {input input} sink bidir sink input source_cell output sink} {
    set terms(getBTerms) $ports
    set terms(getITerms) $pins
    puts [vic_port_source net]
}
""")
    assert subprocess.check_output(["tclsh", str(script)], text=True).split() == [
        "input", "invalid", "invalid", "invalid", "none"]


def test_spacing_may_move_the_wire_of_a_net_a_pad_holds(tmp_path):
    import subprocess
    text = (PLUGIN / "glitch_repair.tcl").read_text()
    start = text.index("proc vic_fixed_source")
    script = tmp_path / "source.tcl"
    script.write_text(text[start:text.index("\n}\n", start) + 3] + """
foreach {name type} {pad {PAD INPUT} plain PAD cell CORE} {
    proc $name {method} [list return $name.master]
    proc $name.master {method} [list return $type]
}
foreach {source drivers} {input {} none pad none plain none cell none {} none {pad cell} invalid pad} {
    puts [vic_fixed_source $source $drivers]
}
""")
    assert subprocess.check_output(["tclsh", str(script)], text=True).split() == ["1", "1", "1", "0", "0", "0", "0"]
    assert '$method eq "spacing" && [vic_fixed_source $source_type $drivers]' in text


def test_unsharded_port_reentry_widens_only_remaining_failures(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBEIC_GLITCH_SHARDS", raising=False)
    data = results(tmp_path, [("b", 1.6)])
    path = Path(data[loop.CHECK]["reports"][-1])
    doc = json.loads(path.read_text())
    doc["corners"]["c"]["input_drivers"] = {"b": {"cell": "inv", "pin": "Y"}}
    loop._write(path, doc)
    first = [{"victim": n, "target": n, "method": "spacing", "attempt": 1} for n in ("a", "b")]
    applied = {"victims": {}, "edits": first}
    loop._write(tmp_path / loop.REQUEST_REL, {"applied": applied})
    wider = [first[0], {**first[1], "attempt": 2}]
    for _ in range(2):
        assert loop.request_for_reentry(tmp_path, data, [loop.CHECK])
        assert request(tmp_path) == {"applied": applied, "victims": {}, "edits": wider}
    loop._write(tmp_path / loop.REQUEST_REL, {"applied": {"victims": {}, "edits": wider}})
    assert not loop.request_for_reentry(tmp_path, data, [loop.CHECK])


def with_ports(data, nets):
    path = Path(data[loop.CHECK]["reports"][-1])
    doc = json.loads(path.read_text())
    doc["corners"]["c"]["input_drivers"] = {net: {"cell": "inv", "pin": "Y"} for net in nets}
    loop._write(path, doc)
    return data


def spacing(nets, attempts):
    return [{"victim": net, "target": net, "method": "spacing", "attempt": attempts.get(net, 1)}
            for net in nets]


def baseline_of_three_ports(tmp_path):
    ports = ("a", "b", "c")
    data = with_ports(results(tmp_path, [("a", 1.6), ("b", 1.5), ("c", 1.5)]), ports)
    assert loop.after_check(tmp_path, data, ROWS)
    assert request(tmp_path) == {"victims": {}, "edits": spacing(ports, {})}
    return ports


def test_a_pass_with_fewer_violations_that_worsens_one_victim_escalates_only_the_failing_victims(tmp_path):
    ports = baseline_of_three_ports(tmp_path)
    # a and b are repaired. c still fails, by more than before, and one case turns unresolved.
    data = with_ports(results(tmp_path, [("c", 1.7)], netlist="b", unresolved={"no_deck": 1}), ports)
    assert loop.after_check(tmp_path, data, ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    assert "victim c" in ledger(tmp_path)["passes"][1]["decision"]
    assert request(tmp_path) == {"victims": {}, "edits": spacing(ports, {"c": 2})}


def test_an_escalated_pass_is_adopted_by_the_strict_rule(tmp_path):
    ports = baseline_of_three_ports(tmp_path)
    loop.after_check(tmp_path, with_ports(results(tmp_path, [("c", 1.7)], netlist="b"), ports), ROWS)
    assert loop.after_check(tmp_path, with_ports(results(tmp_path, [], netlist="c"), ports), ROWS) is False
    assert ledger(tmp_path)["adopted"] == 2 and "escalation" not in ledger(tmp_path)


def test_an_escalated_pass_worse_than_the_adopted_one_is_not_adopted(tmp_path):
    ports = baseline_of_three_ports(tmp_path)
    loop.after_check(tmp_path, with_ports(results(tmp_path, [("c", 1.7)], netlist="b"), ports), ROWS)
    # c is now worse than in the adopted baseline: the strict rule keeps the baseline.
    assert loop.after_check(tmp_path, with_ports(results(tmp_path, [("c", 1.75)], netlist="c"), ports), ROWS)
    assert ledger(tmp_path)["adopted"] == 0
    assert request(tmp_path) == {"victims": {}, "final": True}


@pytest.mark.parametrize("now, other", [
    ([("c", 1.7)], {"middle": "FAIL"}),  # another row got worse
    ([("a", 1.6), ("b", 1.5), ("c", 1.7)], {}),  # no violation fewer
])
def test_no_escalation_without_progress_on_every_other_count(tmp_path, now, other):
    ports = baseline_of_three_ports(tmp_path)
    loop.after_check(tmp_path, with_ports(results(tmp_path, now, netlist="b", **other), ports), ROWS)
    assert "escalation" not in ledger(tmp_path)
    assert request(tmp_path) == {"victims": {}, "edits": spacing(ports, {n: 2 for n in ports})}


def test_two_tracks_only_where_one_was_not_enough_and_a_new_victim_starts_at_one(tmp_path):
    """The reroute opened a new victim z: the pass is not adopted, but it has fewer violations, so the search
    goes on from it. Neither the repaired victims nor the new one are widened with the failing one."""
    ports = baseline_of_three_ports(tmp_path)
    data = with_ports(results(tmp_path, [("c", 1.7), ("z", 1.5)], netlist="b"), ports)
    assert loop.after_check(tmp_path, data, ROWS)
    assert ledger(tmp_path)["adopted"] == 0 and ledger(tmp_path)["escalation"] == 1
    edits = [edit for edit in spacing(ports, {}) if edit["target"] != "c"]
    assert request(tmp_path) == {"victims": {}, "edits": edits + spacing(["c", "z"], {"c": 2})}


def test_a_core_victim_is_upsized_once_two_tracks_were_not_enough(tmp_path):
    failing = [("n1", 1.5)]
    for rank in (1, 2):
        assert loop.after_check(tmp_path, results(tmp_path, failing), ROWS)
        assert request(tmp_path) == {"victims": {}, "edits": spacing(["n1"], {"n1": rank})}
    assert loop.after_check(tmp_path, results(tmp_path, failing), ROWS)
    assert request(tmp_path) == {"victims": {"n1": 1}}
    # A gain keeps the upsize; the spent spacing attempts do not come back.
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.42)], netlist="b"), ROWS)
    assert request(tmp_path) == {"victims": {"n1": 2}}


@pytest.mark.parametrize("attempt", [1, 2])
def test_a_rule_global_routing_dropped_goes_and_is_never_asked_wider(tmp_path, monkeypatch, attempt):
    """b\\[1\\] got no room: its attempt goes back by one, it asks for no wider one and its driver is next.
    n still has an attempt, so its spacing goes on in the same request."""
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path))
    nets = ["b\\[1\\]", "kept", "n"]
    applied = {"victims": {}, "edits": spacing(nets, {nets[0]: attempt})}
    loop._write(tmp_path / loop.REQUEST_REL, {"applied": applied})
    row = results(tmp_path, [(nets[0], 1.5), ("n", 1.5)])
    loop._write(tmp_path / "steps" / loop.PRODUCER / "result.json",
                {"native_metrics": {loop.SPACING_DROPPED: ["b[1]"]}})
    assert loop.request_for_reentry(tmp_path, {loop.CHECK: row[loop.CHECK]}, [loop.CHECK])
    kept = spacing(nets[:1], {}) if attempt == 2 else []
    expected = {"spacing_dropped": nets[:1], "victims": {nets[0]: 1}, "edits": kept + spacing(["kept"], {}) + spacing(["n"], {"n": 2})}
    assert request(tmp_path) == {"applied": applied, **expected}


@pytest.mark.parametrize("last", ["one", "two", "driver"])
def test_a_spacing_pass_without_a_fail_but_unresolved_does_not_end_the_search(tmp_path, last):
    """Spacing clears a's FAIL but leaves z without a verdict: not adopted, and no base to go on from. Two
    tracks, then the driver, still follow from the adopted pass, as an upsize would on its own."""
    clean = {"one": ({}, 1), "two": ({}, 2), "driver": ({"a": 1}, 0)}[last]
    seen = []
    loop.begin(tmp_path, ROWS)
    while True:
        path = tmp_path / loop.REQUEST_REL
        selected = json.loads(path.read_text()) if path.is_file() else {}
        design = (selected.get("victims") or {}, max((e["attempt"] for e in selected.get("edits") or []), default=0))
        seen.append(design)
        unresolved = design[1] > 0 and design != clean
        cases = [("a", 1.5)] if design == ({}, 0) else []
        if not loop.after_check(tmp_path, results(
                tmp_path, cases, netlist=str(design), unresolved={"x": 1} if unresolved else None,
                unresolved_nets=["z"] if unresolved else []), ROWS):
            break
    steps = [({}, 0), ({}, 1), ({}, 2), ({"a": 1}, 0)]
    assert seen == steps[:steps.index(clean) + 1]
    recorded = ledger(tmp_path)
    assert "escalation" not in recorded and recorded["adopted"] == len(seen) - 1


def test_upsizing_after_kept_spacing_passes_goes_on_from_them(tmp_path):
    """One track repairs b, two do not repair a; b's rule stays while a's driver is strengthened, rank by rank."""
    loop.begin(tmp_path, ROWS)
    seen = []
    while True:
        path = tmp_path / loop.REQUEST_REL
        selected = json.loads(path.read_text()) if path.is_file() else {}
        tracks = {e["target"]: e["attempt"] for e in selected.get("edits") or [] if e["method"] == "spacing"}
        rank = (selected.get("victims") or {}).get("a", 0)
        seen.append((rank, tracks))
        excess = {0: 0.4, 1: 0.3, 2: 0.0}[rank] - 0.05 * tracks.get("a", 0)
        cases = ([("a", 1.4 + excess)] if excess > 0 else []) + ([] if tracks.get("b") else [("b", 1.5)])
        if not loop.after_check(tmp_path, results(tmp_path, cases, netlist=str(seen[-1])), ROWS):
            break
    both = {"a": 2, "b": 1}
    assert seen == [(0, {}), (0, {"a": 1, "b": 1}), (0, both), (1, both), (2, both)]
    recorded = ledger(tmp_path)
    assert recorded["passes"][recorded["adopted"]]["excess_v"] == {}


def sharded_requests(project, monkeypatch, nets, *, refused=(), dropped=(), rounds=6):
    """The official sharded flow: a run from the producer consumes the request, then a run of the check alone
    plans the next one. The native step is the shipped one; only OpenROAD's own metrics are given."""
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic import glitch_repair as repair
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(project))
    monkeypatch.setattr(repair.GlitchVictimRepair, "config", {"DESIGN_DIR": project}, raising=False)
    monkeypatch.setattr(repair.GlitchVictimRepair, "extract_env", lambda self, kw: (kw, {}))
    path, steps, asked = project / loop.REQUEST_REL, project / "steps", []
    for _ in range(rounds):
        loop.begin(project, [loop.PRODUCER])
        selected = json.loads(path.read_text()) if path.is_file() else {}
        edits, victims = selected.get("edits") or [], selected.get("victims") or {}
        done = [edit for edit in edits if edit["target"] not in refused]
        native = {loop.CHANGED: int(bool(done or set(victims) - set(refused))), loop.EDIT_ERRORS: 0,
                  "vibeic__glitch_repair__fallback_edits": len(done)}
        monkeypatch.setattr(repair.ResizerStep, "run", lambda self, state, **kw: ({}, dict(native)))
        _, metrics = repair.GlitchVictimRepair.run(object.__new__(repair.GlitchVictimRepair), None)
        metrics = {**metrics, loop.SPACING_DROPPED: [e["target"] for e in done if e["target"] in dropped]}
        loop._write(steps / "routing_and_cell_filler/state_out.json", {"odb": "routed.odb"})
        loop._write(steps / loop.PRODUCER / "vibeic_rcxbeforerepair/state_in.json", {"odb": "routed.odb"})
        loop._write(steps / loop.PRODUCER / "state_out.json", {"metrics": metrics})
        loop._write(steps / loop.PRODUCER / "result.json", {"status": "PASS", "native_metrics": metrics, "native_steps": [
            {"name": "Vibeic.GlitchVictimRepair", "ran": True, "status": "PASS", "metrics": metrics}]})
        loop.begin(project, [loop.CHECK])
        row = results(project, [(net, 1.5) for net in nets])
        assert loop.request_for_reentry(project, {loop.CHECK: row[loop.CHECK]}, [loop.CHECK])
        selected = json.loads(path.read_text())
        asked.append((selected["victims"], {e["target"]: e["attempt"] for e in selected.get("edits") or []}))
    return asked


@pytest.mark.parametrize("nets", [("core", "clock"), ("clock",)])
def test_a_refused_spacing_edit_does_not_stop_the_sharded_repair(tmp_path, monkeypatch, nets):
    asked = sharded_requests(tmp_path, monkeypatch, nets, refused=["clock"])
    two = dict.fromkeys(nets, 2)
    assert asked == [({}, dict.fromkeys(nets, 1)), ({}, two)] + [(dict.fromkeys(nets, n), two) for n in (1, 2, 3, 4)]


def test_the_sharded_repair_never_asks_again_for_a_dropped_rule(tmp_path, monkeypatch):
    asked = sharded_requests(tmp_path, monkeypatch, ("core", "tight"), dropped=["tight"])
    assert asked == [({}, {"core": 1, "tight": 1}), ({"tight": 1}, {"core": 2})] + [
        ({"tight": n + 1, "core": n}, {"core": 2}) for n in (1, 2, 3, 4)]
    # A new route starts without the list.
    loop.begin(tmp_path, ["routing_and_cell_filler"])
    assert not (tmp_path / loop.REQUEST_REL).exists()


def test_commands_of_a_trial_the_producer_did_not_run_are_not_the_measured_route(tmp_path, monkeypatch):
    """The adopted design is the unrepaired one: its regeneration runs no command (only `changed` 0 is reported),
    so the commands left by the rejected trial must not become the base of a sharded request."""
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path))
    steps = tmp_path / "steps"
    loop._write(steps / "routing_and_cell_filler/state_out.json", {"odb": "routed.odb"})
    loop._write(steps / loop.PRODUCER / "vibeic_rcxbeforerepair/state_in.json", {"odb": "routed.odb"})
    loop._write(steps / loop.PRODUCER / "state_out.json", {"metrics": {loop.CHANGED: 0}})
    loop._write(steps / loop.PRODUCER / "result.json", {"status": "PASS", "native_metrics": {loop.CHANGED: 0}, "native_steps": [
        {"name": "Vibeic.GlitchVictimRepair", "ran": True, "status": "PASS"}]})
    loop._write(tmp_path / loop.REQUEST_REL, {"victims": {}, "final": True, "applied": {"victims": {"n": 3}, "edits": []}})
    loop.begin(tmp_path, [loop.CHECK])
    assert not (tmp_path / loop.REQUEST_REL).exists()


def test_dropped_rules_do_not_keep_the_loop_running(tmp_path):
    """Every rule dropped on every pass, nothing ever improves: the search still ends."""
    loop.begin(tmp_path, ROWS)
    seen = []
    while True:
        path = tmp_path / loop.REQUEST_REL
        selected = json.loads(path.read_text()) if path.is_file() else {}
        row = results(tmp_path, [("n1", 1.5), ("n2", 1.5)])
        row[loop.PRODUCER]["native_metrics"][loop.SPACING_DROPPED] = [
            edit["target"] for edit in selected.get("edits") or [] if edit["method"] == "spacing"]
        seen.append(json.dumps(selected, sort_keys=True))
        assert len(seen) < 40
        if not loop.after_check(tmp_path, row, ROWS):
            break
    assert len(seen) == len(set(seen)) and '"attempt": 2, "method": "spacing"' not in "".join(seen)


def test_the_routers_agree_on_the_nets_without_their_rule(tmp_path):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic import glitch_repair as repair
    log = "".join(f"[WARNING GRT-0273] Disabled NDR (to reduce congestion) for net: {net}\n"
                  for net in ("b\\[1\\]", "u.x", "clk"))
    edits = spacing(["b\\[1\\]", "u\\.x", "roomy"], {})
    dropped = repair.dropped_spacing(log, edits)
    assert dropped == ["b\\[1\\]", "u.x"]  # clk carries a rule of the design, not of the repair
    assert repair.dropped_spacing("no warning", edits) == []
    with pytest.raises(repair.StepError):
        repair.dropped_spacing(log + "[WARNING GRT-0273] message limit (1000) reached.", edits)
    script = repair.without_dropped_rules("source io.tcl\nread_current_odb\ndetailed_route\n", dropped)
    assert script.index("read_current_odb") < script.index("setNonDefaultRule NULL") < script.index("detailed_route")
    assert "foreach name {{b\\[1\\]} {u.x}} {" in script and "vic_glitch_spacing_*" in script
    with pytest.raises(repair.StepError):
        repair.without_dropped_rules("detailed_route\n", dropped)
    assert repair.SPACING_DROPPED == loop.SPACING_DROPPED


def test_escalation_leaves_a_guard_band_victim_on_the_attempt_it_has(tmp_path):
    ports = baseline_of_three_ports(tmp_path)
    data = with_ports(results(tmp_path, [("c", 1.7)], netlist="b"), ports)
    with_guard_band(tmp_path, ["b"])
    assert loop.after_check(tmp_path, data, ROWS)
    assert request(tmp_path) == {"victims": {}, "edits": spacing(ports, {"c": 2})}


def test_a_request_on_a_repaired_route_keeps_its_route_flag(tmp_path):
    import glitch_repair_loop as loop
    request = tmp_path / loop.REQUEST_REL
    request.parent.mkdir(parents=True)
    saved = {"victims": {}, "edits": [{"attempt": 1, "method": "spacing", "target": "n1", "victim": "n1"}],
             "keep_route": True, "avoid": [[0, 0, 50, 50]]}
    request.write_text(json.dumps({**saved, "trial": {}}))
    loop.begin(tmp_path, ["post_route_timing_repair", "routed_candidate_physical_checks"])
    assert json.loads(request.read_text()) == saved


def test_every_later_request_keeps_the_route_flag(tmp_path):
    path = tmp_path / loop.REQUEST_REL
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"victims": {}, "keep_route": True, "avoid": [[0, 0, 50, 50]]}))
    assert loop.after_check(tmp_path, results(tmp_path, [("n1", 1.455)]), ROWS) is True
    assert request(tmp_path)["keep_route"] is True and request(tmp_path)["avoid"]
    # The trial left no measurement: the request that regenerates the adopted design.
    assert loop.after_check(tmp_path, {}, ROWS) is True
    assert request(tmp_path)["final"] is True and request(tmp_path)["keep_route"] is True and request(tmp_path)["avoid"]
    # A check that runs without the row that routes.
    path.write_text(json.dumps({"victims": {}, "keep_route": True, "avoid": [[0, 0, 50, 50]]}))
    assert loop.request_for_reentry(tmp_path, results(tmp_path, [("n1", 1.455)]), [loop.CHECK]) is True
    assert request(tmp_path)["keep_route"] is True and request(tmp_path)["avoid"]


def linear(*levels):
    return {"peaks": [{"net": name, "peak_v": peak, "margin_v": margin}
                      for name, peak, margin in levels], "nets_not_measured": 0, "unannotated": {}}


def test_early_spacing_uses_each_margin_and_restores_on_a_tie(tmp_path, monkeypatch):
    monkeypatch.setattr(glitch, "declared_guards", lambda: {"g_screen": 0, "a_screen_margin_fraction": .15})
    plan = loop.EarlySpacing(tmp_path)
    assert plan.rank(linear(("a", .86, 1), ("b", .43, .5), ("c", .85, 1)))
    assert [e["target"] for e in plan.pending["edits"]] == ["a", "b"]
    first = plan.pending
    assert plan.rank(linear(("a", .87, 1)))
    assert {e["target"]: e["attempt"] for e in plan.pending["edits"]} == {"a": 2, "b": 1}
    assert plan.rank(linear(("new", .92, 1)))
    assert plan.pending == first
    assert not plan.rank(linear(("a", .87, 1)))


def test_early_spacing_does_not_treat_missing_peaks_as_improvement(tmp_path):
    plan = loop.EarlySpacing(tmp_path)
    assert plan.rank(linear(("a", 2, 1)))
    assert plan.rank({**linear(), "nets_not_measured": 1})
    assert plan.pending == {}
    assert not plan.rank(linear(("a", 2, 1)))


def test_early_spacing_stops_when_clear_and_respects_explicit_requests(tmp_path):
    plan = loop.EarlySpacing(tmp_path)
    assert plan.rank(linear(("a", 2, 1)))
    assert not plan.rank(linear(("a", 0, 1)))
    assert plan.pending is None
    loop._write(tmp_path / loop.REQUEST_REL, {"victims": {"x": 1}})
    assert not loop.EarlySpacing(tmp_path).rank(linear(("a", 2, 1)))


@pytest.mark.parametrize("failed", [False, True])
def test_engine_replays_early_spacing_before_simulation(tmp_path, monkeypatch, failed):
    import flow_native_adapters
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: None)
    trials, simulated = [], []

    def execute(project, directory, tool, route, **kwargs):
        edits = loop._read(project / loop.REQUEST_REL).get("edits", [])
        trials.append(len(edits))
        if failed and edits:
            return {"detail": "preparation failed"}
        if "early_spacing" in tool and tool["early_spacing"](linear(("a", 2 if not edits else 0, 1))):
            return {"detail": "rerouting"}
        simulated.append(len(edits))
        return {"metrics": {"errors": 0}, "ran": True, "exit_code": 0}

    monkeypatch.setattr(flow_native_adapters, "execute", execute)
    routing = script_row(tmp_path, "routing_and_cell_filler",
                         "import pathlib,sys; pathlib.Path(sys.argv[1], 'state_out.json').write_text('{}')")
    check = script_row(tmp_path, loop.CHECK, "")
    check["tool"] = {"kind": "adapter", "adapter": "physical_state"}
    producer = PRODUCER_SCRIPT.replace('["victims"]', '["edits"]')
    rows = [routing, script_row(tmp_path, loop.PRODUCER, producer), check]
    route = {"entry_step": rows[0]["name"], "verify_through": rows[-1]["name"],
             "delivery_target": "rtl", "input_contract": "original"}
    engine.run(tmp_path, table={"steps": rows}, route=route)
    assert trials == ([0, 1, 0] if failed else [0, 1])
    assert simulated == ([0] if failed else [1])
