"""T98: steps 19 (CTS) and 20 (post-CTS hold repair) on LibreLane.

The runner, the contract and the gates run for real. Only an EDA tool's file
writes are substituted, at the process edge (`_docker_exec`, the contract's
`subprocess.run` / `run_chain`).
"""
import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
sys.path.insert(0, str(PROGRAMS / 'tests'))
contract = importlib.import_module('librelane_contract')
from _stated_eda_image import mock_docker_route, state_the_image  # noqa: E402

CORNERS = ['nom_tt_025C_5v00', 'nom_ss_125C_4v50', 'nom_ff_n40C_5v50']


def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    return path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(contract, '_CAPABILITY', {}, raising=False)
    state_the_image(monkeypatch)   # the identity is stated, never asked of this host
    mock_docker_route(monkeypatch)  # substituted process edge; LOCAL controls override it
    for name in ('VIBEIC_LIBRELANE_IMAGE', 'VIBEIC_LIBRELANE_PDK_ROOT'):
        monkeypatch.delenv(name, raising=False)


# ------------------------------------------------------------ the real deck ---


# ------------------------------------------------------------- the switch ---


# ------------------------------------------------------ the declared config ---

def _l19(project, max_fanout='4', scope='gf*', *, pdk='gfX'):
    root = project / 'phase1/generated_docs'
    put(root / 'L8_TIMING_WAVEFORM.json', {'clock_domains': [
        {'role': 'primary', 'period_ns': 24, 'source_pin': 'clk'}]})
    put(root / 'L9_INTEGRATION_SPEC.json', {'top_module': 'core'})
    rows = [] if max_fanout is None else [
        {'token': 'MAX_FANOUT_CONSTRAINT', 'scope': scope, 'value': max_fanout,
         'source': 'L9_constraints.txt', 'line': 53}]
    put(root / 'L19_CONSTRAINTS_PDK.json', {'fields': {
        'pdk_target': pdk, 'constraint_declarations': rows}})
    put(project / 'input/submission_template/tapeout_declaration.json',
        {'answers': {'top_cell': 'chip_top'}})


def test_emit_config_caps_cts_clusters_at_the_declared_fanout(tmp_path):
    _l19(tmp_path)
    result = contract.emit_config(tmp_path, 'gfX', tmp_path / 'c.json')
    assert result['CTS_SINK_CLUSTERING_SIZE'] == result['MAX_FANOUT_CONSTRAINT'] == 4
    provenance = json.loads((tmp_path / 'c.provenance.json').read_text())
    assert 'MAX_FANOUT_CONSTRAINT' in provenance['CTS_SINK_CLUSTERING_SIZE']
    _l19(tmp_path, max_fanout=None)
    assert 'CTS_SINK_CLUSTERING_SIZE' not in contract.emit_config(
        tmp_path, 'gfX', tmp_path / 'c.json')


def test_derived_step_config_keeps_the_step_and_records_every_change(tmp_path):
    cfg = put(tmp_path / 'OpenROAD.STAMidPNR.json', {'meta': {'step': 'OpenROAD.STAMidPNR'},
                                                     'PNR_CORNERS': None})
    put(tmp_path / 'OpenROAD.STAMidPNR.views.json', {'inputs': ['odb'], 'outputs': []})
    out = contract.derive_step_config(cfg, tmp_path / 'OpenROAD.STAMidPNR@c1.json',
                                      {'PNR_CORNERS': (['c1'], 'one corner per run')})
    doc = json.loads(out.read_text())
    assert doc['meta']['step'] == 'OpenROAD.STAMidPNR' and doc['PNR_CORNERS'] == ['c1']
    prov = json.loads(out.with_suffix('.provenance.json').read_text())
    assert prov['keys'] == {'PNR_CORNERS': 'one corner per run'}
    assert prov['derived_from_sha256'] == contract.digest(cfg)
    assert json.loads(contract.views_path(out).read_text())['inputs'] == ['odb']


def test_only_a_vibeic_step_gets_the_plugin_on_its_path(tmp_path, monkeypatch):
    project = tmp_path / 'p'
    views = {k: write(project / f'in/x.{k}', k) for k in ('odb', 'def', 'nl', 'sdc')}
    state = put(project / 'in/state.json', {k: str(v) for k, v in views.items()})
    calls = []

    def tool(cmd, **_):
        calls.append(cmd)
        out = Path(cmd[cmd.index('-o') + 1])
        put(out / 'state_out.json', {k: str(v) for k, v in views.items()})
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    monkeypatch.setattr(contract, 'image_capability', lambda *a: None)
    monkeypatch.setattr(contract.subprocess, 'run', tool)
    steps = []
    for step in ('OpenROAD.CTS', 'Vibeic.ClockPathDriveSizing'):
        steps.append((step, put(project / f'cfg/{step}.json', {'meta': {'step': step}}), state))
    folders = contract.run_chain(project, 'img', steps, pdk_root='/pdk')
    root = str(contract.PLUGIN_ROOT.resolve())
    programs = str(contract.PLUGIN_ROOT.parent.resolve())
    assert f'PYTHONPATH={root}' not in calls[0]
    assert f'PYTHONPATH={root}' in calls[1] and f'{programs}:{programs}:ro' in calls[1]


def test_the_plugin_step_sources_the_runners_one_sizing_pass():
    pkg = contract.PLUGIN_ROOT / 'librelane_plugin_vibeic'
    init = (pkg / '__init__.py').read_text()
    tcl = (pkg / 'clock_path_drive_sizing.tcl').read_text()
    assert 'id = "Vibeic.ClockPathDriveSizing"' in init
    assert 'source $::env(VIBEIC_CLKPATH_SIZING_TCL)' in tcl
    assert 'swapMaster' not in tcl          # the algorithm lives in the runner only
    assert '_vic_prects_insts' in tcl and 'write_views' in tcl
    assert 'utl::metric_integer "vibeic__cts__max_fanout"' in tcl


# ------------------------------------------------- the split, end to end ---


# ------------------------------------------------------------------ gates ---

def _handoff(project, hold, *, stale=False, corners=CORNERS, extra=None,
             buffers=2, cap=4, drop=()):
    """The receipt and views as the runner leaves them after the split."""
    pnr = project / 'phase3/stage3/pnr'
    put(project / 'phase3/librelane_switch.json',
        {'steps': {'19': 'librelane', '20': 'librelane'}})
    defs = {}
    master = 'clkbuf_8' if buffers else 'inv_1'
    body = ('VERSION 5.8 ;\nDESIGN chip_top ;\nCOMPONENTS 2 ;\n'
            f'- u1 {master} + PLACED ( 0 0 ) N ;\n- u2 {master} + PLACED ( 1 0 ) N ;\n'
            'END COMPONENTS\nEND DESIGN\n')
    for name in ('post_cts.def', 'post_hold.def'):
        defs[name] = write(pnr / name, body)
    rpt = write(project / 'phase3/stage3/cts/clock_tree.rpt',
                'Total number of Clock Roots: 1.\n'
                f'Total number of Buffers Inserted: {buffers}.\n'
                'Total number of Sinks: 9.\n')
    cts_folder = project / 'phase3/librelane/19-cts-hold/01-openroad-cts'
    put(cts_folder / 'config.json', {'meta': {'step': 'OpenROAD.CTS'},
                                     'MAX_FANOUT_CONSTRAINT': cap})
    metrics = {f'timing__hold__ws__corner:{c}': v for c, v in hold.items()}
    metrics['vibeic__cts__max_fanout'] = 3
    metrics.update({f'clock__skew__worst_setup__corner:{c}': -0.12 for c in corners},
                   **{'design__instance__count__hold_buffer': 3}, **(extra or {}))
    for key in drop:
        metrics.pop(key)
    state = put(project / 'phase3/librelane/19-cts-hold/06-openroad-stamidpnr/state_out.json',
                {'metrics': metrics})
    views = {n: {'dest': str(p.relative_to(project)), 'dest_sha256': contract.digest(p)}
             for n, p in (('post_cts_def', defs['post_cts.def']),
                          ('post_hold_def', defs['post_hold.def']), ('cts_rpt', rpt))}
    # This neutral fixture supplies both actual ownership contracts; CTS
    # never inherits the independently mutable post-hold view population.
    if stale:
        write(defs['post_hold.def'], body.replace('( 1 0 )', '( 2 0 )'))


def _gate(name, project, *extra):
    out = project / f'{name}.json'
    proc = subprocess.run([sys.executable, str(PROGRAMS / f'{name}.py'), str(project),
                           '--json', str(out), *extra], capture_output=True, text=True)
    doc = json.loads(out.read_text()) if out.is_file() else {}
    return proc.returncode, doc, proc.stdout + proc.stderr


def test_hold_gate_refuses_a_def_that_is_no_longer_what_the_tool_handed_over(tmp_path):
    _handoff(tmp_path, {c: 0.15 for c in CORNERS}, stale=True)
    rc, doc, text = _gate('hold_closure_check', tmp_path)
    assert rc == 1 and 'HANDOFF_STALE' in text


def test_hold_area_budget_reads_the_resizers_own_area_and_count(tmp_path):
    area = tmp_path / 'reports/phase3/pnr/hold_area.json'
    put(area, {'before_total_area': 1000.0, 'after_total_area': 1010.0,
               'hold_buffer_count': 2})
    rc, doc, _ = _gate('hold_area_budget_check', tmp_path)
    assert rc == 0 and doc['verdict'] == 'PASS' and doc['overhead_pct'] == pytest.approx(0.990099, 1e-4)
    put(area, {'before_total_area': 1000.0, 'after_total_area': 1100.0, 'hold_buffer_count': 40})
    rc, doc, _ = _gate('hold_area_budget_check', tmp_path)
    assert rc == 1 and doc['reason'] == 'AREA_BUDGET_EXCEEDED'
    # The tool measured ZERO hold buffers: nothing to budget, and that is a
    # measurement, not a step that did no work.
    put(area, {'before_total_area': 1000.0, 'after_total_area': 1000.0, 'hold_buffer_count': 0})
    rc, doc, _ = _gate('hold_area_budget_check', tmp_path)
    assert rc == 0 and doc['reason'] == 'NO_HOLD_BUFFERS_NEEDED'


def test_clock_skew_is_a_timing_metric_ppa_can_optimise():
    backend = importlib.import_module('_ppa.backends.librelane')
    assert {'clock__skew__worst_setup', 'clock__skew__worst_hold'} <= set(backend.TIMING_METRICS)


# SOURCE_CONTROL: the complete installed Tcl entry runs under tclsh. Only the
# OpenROAD/ODB process edge and its view writer are replaced; the closure and
# final census are the product source, and the consumer below is the real CLI.
_CTS_FANOUT_WORLD = r"""
namespace eval ord {}; namespace eval sta {}; namespace eval utl {}
set ::insts {}; set ::nets {}; set ::terms {}; set ::metrics [dict create]
set ::inserted 0; set ::pg 0; set ::legal 0; set ::written 0; set ::power_ready 0
proc object {kind name} { interp alias {} $name {} dispatch $kind $name; return $name }
proc net {name} {
    lappend ::nets $name; set ::world_nt($name) {}; set ::world_bt($name) {}
    set ::world_sig($name) SIGNAL; object net $name
}
proc connect {term net} {
    if {[info exists ::world_tn($term)] && $::world_tn($term) ne "NULL"} {
        set old $::world_tn($term); set i [lsearch -exact $::world_nt($old) $term]
        set ::world_nt($old) [lreplace $::world_nt($old) $i $i]
    }
    set ::world_tn($term) $net
    if {$net ne "NULL"} { lappend ::world_nt($net) $term }
}
proc inst {name master} {
    lappend ::insts $name; set ::world_im($name) $master; set ::world_ps($name) PLACED
    set ::world_it($name) {}; object inst $name; object master $master
    foreach {pin dir sig} {I INPUT SIGNAL Z OUTPUT SIGNAL VP INOUT POWER VG INOUT GROUND} {
        set term $name/$pin; lappend ::world_it($name) $term; lappend ::terms $term
        set ::world_ti($term) $name; set ::world_td($term) $dir; set ::world_ts($term) $sig
        set ::world_tp($term) $pin; set ::world_tn($term) NULL; object term $term
    }
}
proc dispatch {kind obj method args} {
    switch -- $kind {
        block {
            switch -- $method {
                getInsts { return $::insts }
                findInst { set x [lindex $args 0]; if {[info exists ::world_im($x)]} {return $x}; return NULL }
                findNet { set x [lindex $args 0]; if {[info exists ::world_nt($x)]} {return $x}; return NULL }
            }
        }
        inst {
            switch -- $method {
                getName { return $obj }
                getMaster { return $::world_im($obj) }
                getITerms { return $::world_it($obj) }
                findITerm { set t $obj/[lindex $args 0]; if {[info exists ::world_tn($t)]} {return $t}; return NULL }
                getPlacementStatus { return $::world_ps($obj) }
                setPlacementStatus { set ::world_ps($obj) [lindex $args 0]; return }
            }
        }
        master { if {$method eq "getName"} { return $obj } }
        net {
            switch -- $method {
                getName { return $obj }
                getITerms { return $::world_nt($obj) }
                getBTerms { return $::world_bt($obj) }
                getSigType { return $::world_sig($obj) }
            }
        }
        term {
            switch -- $method {
                getMTerm { return $obj }
                getInst { return $::world_ti($obj) }
                getIoType { return $::world_td($obj) }
                getSigType { return $::world_ts($obj) }
                getName { return $::world_tp($obj) }
                getNet { return $::world_tn($obj) }
                disconnect { connect $obj NULL; return }
                connect { connect $obj [lindex $args 0]; return }
            }
        }
    }
    error "unsupported DB operation $kind $obj $method $args"
}
object block B
proc ord::get_db_block {} { return B }
proc all_clocks {} { return clock }
proc sta::find_clk_nets {clock} {
    set nets {}; foreach n $::nets { if {$n ni {n_data n_power n_ground}} {lappend nets $n} }; return $nets
}
proc get_cells {args} {
    set n [lindex $args end]
    if {[lsearch -exact $args -of_objects] >= 0} { return [lindex [split $n /] 0] }
    return $n
}
proc get_lib_cells {args} { return $::world_im([lindex $args end]) }
proc get_property {obj field} {
    switch -- $field {
        is_buffer { return [expr {$obj ne "unsafe_role"}] }
        is_inverter { return [expr {$::env(DAMAGE) eq "inverter"}] }
        dont_use { return [expr {$::env(DAMAGE) eq "dont-use"}] }
        is_propagated { return 1 }
        period { return 20 }
        is_register_clock { return 1 }
        lib_pin_name { return I }
        startpoint { return r0/Z }
        slack {
            if {$::env(RETAP) eq "none"} { return 5 }
            if {$::world_tn(r0/I) eq "n_root"} {return 0.2}; return -0.2
        }
    }
    error "unsupported STA property $obj $field"
}
proc get_pins {args} {
    if {[lindex $args 0] eq "-of_objects"} { return [list [lindex $args 1]/I] }
    set pins [lindex $args 0]
    foreach pin $pins { if {![info exists ::world_tn($pin)]} {error "unknown load $pin"} }
    return $pins
}
proc get_full_name {x} { return $x }
proc all_outputs {} { return out }
proc all_registers {} { return r0 }
proc find_timing_paths {args} { return path }
proc sta::worst_slack {which} {
    if {$which eq "-min" && $::env(RETAP) eq "rollback" && $::world_tn(r0/I) eq "n_root"} {return -0.1}
    return 0.1
}
proc sta::total_negative_slack {args} { return 0 }
proc set_propagated_clock {args} {}
proc unset_propagated_clock {args} {}
proc estimate_parasitics {args} { lappend ::events estimate }
proc read_current_odb {} {}
proc utl::metric_integer {key value} { dict set ::metrics $key $value }
proc insert_buffer {args} {
    if {[llength $args] != 8} {error "unexpected insert_buffer arity"}
    array set a $args
    if {[lsort [array names a]] ne [lsort {-buffer_cell -load_pins -buffer_name -net_name}]} {error "wrong native flags"}
    if {$::env(DAMAGE) eq "insert-error"} {error "injected native insert error"}
    incr ::inserted
    # The API accepts base names; a legal receiver may uniquify both names.
    set actual_name "$a(-buffer_name)_native"
    set actual_net "$a(-net_name)_native"
    inst $actual_name $a(-buffer_cell); net $actual_net
    set old $::world_tn([lindex $a(-load_pins) 0])
    connect $actual_name/I $old; connect $actual_name/Z $actual_net
    foreach pin $a(-load_pins) {
        if {$::world_tn($pin) ne $old} {error "mixed source nets"}
        connect $pin $actual_net
    }
    lappend ::events insert
}
proc detailed_placement {args} {
    if {[info exists ::env(PL_MAX_DISPLACEMENT_X)] && [info exists ::env(PL_MAX_DISPLACEMENT_Y)]} {
        if {$args ne {-max_displacement {10 20}}} {error "unexpected placement flags $args"}
    } elseif {$args ne {}} {error "missing pair must use native default: $args"}
    foreach i $::insts { if {![string match vic_cts_fanout_* $i] && $::world_ps($i) ni {LOCKED FIRM COVER}} {error "original cell moved $i"} }
    if {$::env(DAMAGE) eq "placement-error"} {error "injected placement error"}
    set ::legal 1; lappend ::events placement
}
proc check_placement {args} {
    if {$args ne {-verbose}} {error "unexpected check flags"}
    if {$::env(DAMAGE) eq "illegal"} {error "injected illegal placement"}
}
proc set_global_connections {} {
    if {!$::power_ready} {error "native supply connections before power-net initialization"}
    foreach i $::insts { connect $i/VP n_power; connect $i/VG n_ground }
    set ::pg 1; lappend ::events pg
}
proc write_views {} {
    # Preserve the pinned writer's initialization before global connections.
    source $::env(SCRIPTS_DIR)/openroad/common/set_power_nets.tcl
    set_global_connections
    foreach i $::insts {
        if {$::world_tn($i/VP) ne "n_power" || $::world_tn($i/VG) ne "n_ground"} {error "PG absent $i"}
        if {$::world_ps($i) ne "PLACED" && $i ni {spare payload}} {error "placement protection leaked $i"}
    }
    incr ::written; lappend ::events write
    set f [open $::env(WORLD_OUT) w]
    puts $f "meta|$::inserted|$::legal|$::pg|$::written"
    dict for {k v} $::metrics { puts $f "metric|$k|$v" }
    foreach i $::insts { puts $f "inst|$i|$::world_im($i)|$::world_ps($i)" }
    foreach n $::nets { puts $f "net|$n|[join $::world_nt($n) ,]|[join $::world_bt($n) ,]" }
    puts $f "events|[join $::events ,]"
    close $f
}
set ::events {}
foreach n {n_input n_root n_data n_power n_ground} { net $n }
inst origin mux_role; connect origin/Z n_input
if {$::env(DAMAGE) eq "no-role"} {inst root unsafe_role} else {inst root relay_role}
connect root/I n_input; connect root/Z n_root
for {set i 0} {$i < $::env(LOADS)} {incr i} {
    inst leaf$i relay_role; connect leaf$i/I n_root; net n_leaf$i; connect leaf$i/Z n_leaf$i
    inst r$i storage_role; connect r$i/I n_leaf$i
}
inst payload logic_role; connect payload/Z n_data
inst spare spare_role; set ::world_ps(spare) FIRM
for {set i 0} {$i < 17} {incr i} {inst d$i logic_role; connect d$i/I n_data}
if {$::env(DAMAGE) eq "port-load"} {set ::world_bt(n_root) {out_clock}}
if {$::env(DAMAGE) eq "multi-driver"} {connect spare/Z n_root}
set f [open $::env(VIBEIC_CLKPATH_PRECTS_INSTANCES) w]
foreach i $::insts {if {$i ne "root" && ![string match leaf* $i]} {puts $f $i}}
close $f
source $::env(ENTRY)
"""


def _clock_fanout_entry(tmp_path, *, entry="sizing", cap=4, loads=16,
                        damage="none", retap="none", displacement=("10", "20")):
    """Reusable real-entry API; no helper copied out of the product source."""
    import os
    root = tmp_path / "native-boundary"
    common = root / "openroad/common"
    common.mkdir(parents=True)
    for name in ("io.tcl", "resizer.tcl", "set_rc.tcl"):
        write(common / name, "# SOURCE_CONTROL image I/O boundary\n")
    write(common / "set_power_nets.tcl", "set ::power_ready 1\n")
    sizing = write(root / "sizing.tcl", "# sizing process boundary; topology unchanged\n")
    step_dir = PROGRAMS / "librelane_plugins/librelane_plugin_vibeic"
    script = step_dir / ("clock_path_drive_sizing.tcl" if entry == "sizing"
                         else "external_capture_launch_retap_step.tcl")
    output = root / "world.tsv"
    env = dict(os.environ, SCRIPTS_DIR=str(root), VIBEIC_CLKPATH_PRECTS_INSTANCES=str(root / "pre.txt"),
               VIBEIC_CLKPATH_SIZING_TCL=str(sizing), ENTRY=str(script), WORLD_OUT=str(output),
               LOADS=str(loads), DAMAGE=damage, RETAP=retap,
               PL_MAX_DISPLACEMENT_X="10", PL_MAX_DISPLACEMENT_Y="20")
    for key, value in zip(("PL_MAX_DISPLACEMENT_X", "PL_MAX_DISPLACEMENT_Y"), displacement):
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    if cap is None:
        env.pop("MAX_FANOUT_CONSTRAINT", None)
    else:
        env["MAX_FANOUT_CONSTRAINT"] = str(cap)
    harness = write(root / "run.tcl", _CTS_FANOUT_WORLD)
    proc = subprocess.run(["tclsh", str(harness)], text=True,
                          capture_output=True, env=env, timeout=15)
    write(root / "stdout.log", proc.stdout)
    write(root / "stderr.log", proc.stderr)
    put(root / "PROCESS.json", {"scope": "SOURCE_CONTROL", "argv": ["tclsh", str(harness)],
                                "rc": proc.returncode, "entry": entry, "cap": cap,
                                "loads": loads, "damage": damage, "retap": retap})
    lines = [x.split("|") for x in output.read_text().splitlines()] if output.exists() else []
    metrics = {x[1]: int(x[2]) for x in lines if x[0] == "metric"}
    nets = {x[1]: x[2].split(",") if x[2] else [] for x in lines if x[0] == "net"}
    instances = {x[1]: (x[2], x[3]) for x in lines if x[0] == "inst"}
    return SimpleNamespace(rc=proc.returncode, text=proc.stdout + proc.stderr,
                           metrics=metrics, nets=nets, instances=instances,
                           rows=lines, written=output.exists())


def _clock_fanout_gate(project, run, cap):
    _handoff(project, {c: 0.15 for c in CORNERS}, cap=cap, extra=run.metrics)
    return _gate("cts_quality_check", project)


@pytest.mark.parametrize("entry", ["sizing", "retap"])
@pytest.mark.parametrize("damage,reason", [
    ("no-role", "BUFFER_UNAVAILABLE"), ("inverter", "BUFFER_UNAVAILABLE"),
    ("dont-use", "BUFFER_UNAVAILABLE"), ("insert-error", "injected native insert error"),
    ("placement-error", "injected placement error"), ("illegal", "injected illegal placement"),
    ("port-load", "LOAD_UNSUPPORTED"), ("multi-driver", "DRIVER_UNSUPPORTED"),
])
def test_clock_fanout_unusable_native_state_refuses_without_views(tmp_path, entry, damage, reason):
    run = _clock_fanout_entry(tmp_path, entry=entry, damage=damage)
    observed = "VIC_CTS_FANOUT_REFUSED" if run.rc == 1 and not run.written else (
        f"rc={run.rc},written={run.written},max={run.metrics.get('vibeic__cts__max_fanout')}")
    assert observed == "VIC_CTS_FANOUT_REFUSED", {"actual_receiver_outcome": observed, "raw": run.text}
    assert reason in run.text, run.text


@pytest.mark.parametrize("cap", [0, 1])
def test_clock_fanout_impossible_cap_is_bounded_refusal(tmp_path, cap):
    run = _clock_fanout_entry(tmp_path, cap=cap)
    observed = "UNSPLITTABLE" if run.rc == 1 and not run.written else f"rc={run.rc},written={run.written}"
    assert observed == "UNSPLITTABLE", {"actual_receiver_outcome": observed, "raw": run.text}
    assert "CAP_UNSPLITTABLE" in run.text


@pytest.mark.parametrize("cap,loads", [(4, 4), (1, 1), (None, 16)])
def test_clock_fanout_valid_or_undeclared_population_is_unchanged(tmp_path, cap, loads):
    run = _clock_fanout_entry(tmp_path, cap=cap, loads=loads)
    assert run.rc == 0 and run.written, run.text
    assert run.metrics["vibeic__cts__max_fanout"] == loads
    assert not any(x.startswith("vic_cts_fanout_") for x in run.instances)


