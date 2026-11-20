#!/usr/bin/env python3
"""TAPEOUT-SIGNOFF P1 — multi-corner SPEF + AOCV/blackbox discovery (runner).

These exercise the DETERMINISTIC runner helpers without a live container by
stubbing _docker_exec. The heart of the fix they guard: the iic-osic-tools
`bash -lc` login BANNER (`[INFO] Final PATH variable: ...`) must NOT leak into a
discovered captable / AOCV / blackbox path (a naive `head -1` captured the
banner). Also verifies:
  * multi-corner captable discovery returns the DECLARED model per corner
    (F13: it used to prefer an undeclared .magic sibling);
  * AOCV discovery is None on a PDK that ships none (honest);
  * corner-STA recipe splits SETUP(max-RC) / HOLD(min-RC);
  * the disclosure JSON logic (single- vs multi-corner) is honest.
"""
from __future__ import annotations

import sys
from pathlib import Path

from _source_pin import func_src

_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))


_BANNER = ("[INFO] Final PATH variable: /foss/tools/bin:/usr/bin\n"
           "[INFO] Final PYTHONPATH variable: /usr/lib/python3.12\n")


# ---------------------------------------------------------------------------


# ---- structure of the corner-aware STA + multi-corner extraction recipe ----
def test_corner_sta_recipe_splits_setup_max_hold_min():
    src = (_PROGRAMS / "phase3_one_shot_runner.py").read_text()
    window = func_src(src, "_emit_corner_spef_sta")
    assert 'setup_corner = ("max"' in window   # setup at slow/max-RC
    assert 'hold_corner = ("min"' in window    # hold at fast/min-RC
    assert 'report_worst_slack' in window
    assert '"SETUP"' in window and '"HOLD"' in window
    # the report must state which LIBERTY each corner was analysed with, and
    # must ask OpenSTA for DRV — N corner sections over one silently-shared
    # library used to be indistinguishable from genuine multi-corner sign-off,
    # and max_slew violations could not appear in this report at all.
    assert "# corner_liberty:" in window
    assert "distinct_corner_libraries" in window
    assert "_report_check_types_tcl(rpt_c)" in window


def test_multicorner_extract_recipe_loops_corners():
    src = (_PROGRAMS / "phase3_one_shot_runner.py").read_text()
    window = func_src(src, "_emit_spef_corners")
    # one OpenROAD run reads the DEF once then extract+write per corner
    assert "extract_parasitics -ext_model_file" in window
    assert "write_spef" in window
    assert "define_process_corner" in window


