"""The ORFS layout import writes native views after reading a DEF (::libs must be bound)."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from flow_ppa_handoff import powered_script


def test_def_read_binds_librelanes_globals_before_write_views():
    lines = powered_script("/x/declared.pnl.v").splitlines()
    assert lines.index("read_def $::env(CURRENT_DEF)") < lines.index("set_global_vars") < lines.index("write_views")


def _scripts_dir():
    try:
        import librelane
    except ImportError:
        return None
    path = Path(librelane.__file__).parent / "scripts"
    return path if (path / "openroad/common/io.tcl").is_file() else None


def _sky130_hd():
    root = Path(os.environ.get("PDK_ROOT") or "/nonexistent") / "sky130A/libs.ref/sky130_fd_sc_hd"
    tlef, lef = root / "techlef/sky130_fd_sc_hd__nom.tlef", root / "lef/sky130_fd_sc_hd.lef"
    return (tlef, lef) if tlef.is_file() and lef.is_file() else None


@pytest.mark.skipif(not (shutil.which("openroad") and _scripts_dir() and _sky130_hd()),
                    reason="needs OpenROAD, LibreLane scripts and the sky130A PDK (the EDA image)")
@pytest.mark.parametrize("bind, ok", [(True, True), (False, False)])
def test_write_views_cell_lists_after_a_def_read_in_openroad(tmp_path, bind, ok):
    tlef, lef = _sky130_hd()
    (tmp_path / "t.def").write_text(
        "VERSION 5.8 ;\nDIVIDERCHAR \"/\" ;\nBUSBITCHARS \"[]\" ;\nDESIGN t ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 20000 20000 ) ;\nCOMPONENTS 1 ;\n"
        "- u0 sky130_fd_sc_hd__inv_1 + PLACED ( 2000 2720 ) N ;\nEND COMPONENTS\nEND DESIGN\n")
    script = tmp_path / "check.tcl"
    script.write_text("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\nread_lefs\n"
                      "read_def $::env(CURRENT_DEF)\n" + ("set_global_vars\n" if bind else "") +
                      "puts \"EXCLUDED [llength [get_timing_excluded_cells]]\"\nexit 0\n")
    (tmp_path / "env.tcl").write_text("")  # io.tcl sources the step's variable file first
    env = dict(os.environ, SCRIPTS_DIR=str(_scripts_dir()), TECH_LEF=str(tlef), CELL_LEFS=str(lef),
               CURRENT_DEF=str(tmp_path / "t.def"), _TCL_ENV_IN=str(tmp_path / "env.tcl"))
    done = subprocess.run(["openroad", "-exit", "-no_init", str(script)], cwd=tmp_path, env=env,
                          capture_output=True, text=True)
    text = done.stdout + done.stderr
    if ok:
        assert "EXCLUDED " in text and 'can\'t read "::libs"' not in text, text[-2000:]
        assert int(text.split("EXCLUDED ")[1].split()[0]) > 0  # the sky130 HD fill/tap/decap cells
    else:
        assert 'can\'t read "::libs"' in text, text[-2000:]  # the failure every ORFS import hit
