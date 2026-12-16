"""Nets inside a hard macro keep the fanout limit the macro's own design input declares
(macro_fanout_scope.py); the parent keeps its limit on every net of its own."""
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_macro_views as views
import macro_fanout_scope as scope


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "input" / "design_src" / "openlane" / "child"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"DESIGN_NAME": "child", "MAX_FANOUT_CONSTRAINT": 16}))
    # The real resolver needs the LibreLane config preprocessor; the document is plain here.
    monkeypatch.setattr(views, "resolve_config", lambda path, raw, pdk, library=None: dict(raw))
    return tmp_path


class Config(dict):
    def copy(self, **changes):
        return Config({**self, **changes})


def config(**extra):
    return Config(PDK="sky130A", STD_CELL_LIBRARY="sky130_fd_sc_hd",
                  MACROS={"child": SimpleNamespace(instances={"mprj": object()})}, **extra)


def test_the_limit_comes_from_the_childs_own_design_input(project):
    assert scope.child_limits(project, config()) == {"mprj": 16.0}


def test_a_child_that_declares_nothing_changes_nothing(project):
    path = project / "input/design_src/openlane/child/config.json"
    path.write_text(json.dumps({"DESIGN_NAME": "child"}))
    assert scope.child_limits(project, config()) == {}
    base = config()
    assert scope.scoped_config(project, base, "OpenROAD.STAPostPNR") is base


def test_only_the_sta_steps_get_the_hook_and_a_prior_hook_stays(project):
    base = config(STA_EXTRA_CORNER_TCL_FILE="/derates/ocv.tcl")
    assert scope.scoped_config(project, base, "OpenROAD.GlobalPlacement") is base
    hooked = scope.scoped_config(project, base, "OpenROAD.STAPostPNR")
    text = Path(hooked["STA_EXTRA_CORNER_TCL_FILE"]).read_text()
    assert text.splitlines()[1] == "source {/derates/ocv.tcl}"
    assert "{mprj} 16" in text


def run_hook(tmp_path, design_sdc, limits, pins_inside=("mprj/a/X", "mprj/b/X")):
    """The hook under tclsh with stand-ins for the OpenSTA commands; returns the commands it issued."""
    if not shutil.which("tclsh"):
        pytest.skip("tclsh missing")
    script = tmp_path / "hook.tcl"
    script.write_text(f"""
proc write_sdc {{args}} {{ set f [open [lindex $args end] w]; puts $f {{{design_sdc}}}; close $f }}
proc current_design {{}} {{ return DESIGN }}
proc all_inputs {{}} {{ return INPUTS }}
proc get_pins {{args}} {{
    if {{[lsearch $args -hierarchical] >= 0}} {{ return {{{' '.join(pins_inside)}}} }}
    return TOPPINS
}}
proc set_max_fanout {{limit objects}} {{ puts "SET $limit $objects" }}
{scope.hook_text(limits)}
""")
    return subprocess.run(["tclsh", str(script)], cwd=tmp_path, capture_output=True, text=True, check=True
                          ).stdout.splitlines()


def test_a_looser_child_limit_raises_the_design_limit_and_pins_the_parents_nets(tmp_path):
    out = run_hook(tmp_path, "set_max_fanout 10.0 [current_design]", {"mprj": 16.0})
    sets = [line for line in out if line.startswith("SET")]
    assert sets == ["SET 16 DESIGN", "SET 10.0 INPUTS", "SET 10.0 TOPPINS", "SET 16 mprj/a/X mprj/b/X"]


def test_a_tighter_child_limit_leaves_the_design_limit_alone(tmp_path):
    out = run_hook(tmp_path, "set_max_fanout 10.0 [current_design]", {"mprj": 8.0})
    assert [line for line in out if line.startswith("SET")] == ["SET 8 mprj/a/X mprj/b/X"]


def test_without_a_design_limit_nothing_is_set(tmp_path):
    out = run_hook(tmp_path, "set_max_transition 1.5 [current_design]", {"mprj": 16.0})
    assert [line for line in out if line.startswith("SET")] == []
