"""tests/test_digital_hardmacro_gen.py — step 37.5ip producer.

The producer's job is to REFUSE precisely. Every numbered precondition in its
own docstring has a case here, and each asserts BOTH the exit code and that
the JSON record was written — upstream's `pad.tcl` refuses with `exit 1` and a
printed message and leaves no machine-readable record, and not doing that is
the one place this producer is deliberately better than upstream.

The LEF is written by Magic and by nothing else, so what is tested here is the
TCL this producer hands it (against upstream's own `scripts/magic/lef.tcl`
shape) and the refusal to stage a pin-less abstract — not Magic itself.
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parent.parent / "digital_hardmacro_gen.py"
sys.path.insert(0, str(PROG.parent))
import digital_hardmacro_gen as mod  # noqa: E402
from test_digital_hardmacro_check import build_gds  # noqa: E402


DEF_OK = """VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN macro_a ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 50000 ) ;
PINS 5 ;
    - clk + NET clk + DIRECTION INPUT + USE SIGNAL
      + PORT
        + LAYER met2 ( -200 -200 ) ( 200 200 )
        + PLACED ( 200 10000 ) N ;
    - dout[0] + NET dout[0] + DIRECTION OUTPUT + USE SIGNAL
      + PORT
        + LAYER met2 ( -200 -200 ) ( 200 200 )
        + PLACED ( 99800 10000 ) N ;
    - dout[1] + NET dout[1] + DIRECTION OUTPUT + USE SIGNAL
      + PORT
        + LAYER met2 ( -200 -200 ) ( 200 200 )
        + PLACED ( 99800 12000 ) N ;
    - vpwr + NET vpwr + DIRECTION INOUT + USE POWER
      + PORT
        + LAYER met3 ( -200 -200 ) ( 200 200 )
        + PLACED ( 50000 49000 ) N ;
    - vgnd + NET vgnd + DIRECTION INOUT + USE GROUND
      + PORT
        + LAYER met3 ( -200 -200 ) ( 200 200 )
        + PLACED ( 50000 1000 ) N ;
END PINS
END DESIGN
"""


def make_project(tmp_path: Path, def_text: str = DEF_OK,
                 gds: bytes = None, name: str = "macro_a") -> Path:
    import _tapeout_declaration as td
    declaration, _ = td.merge_answers(td.blank_declaration(),
                                      {'deliverable': 'HARDMACRO', 'top_cell': name})
    declaration[td.PROVENANCE_KEY] = {
        'deliverable': {'answered_by': 'owner', 'citation': 'fixture input'}}
    path = tmp_path / td.DECLARATION_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(declaration))
    technology = tmp_path / 'reports/phase3/technology_units.json'
    technology.parent.mkdir(parents=True, exist_ok=True)
    technology.write_text(json.dumps({'pdk': 'sky130A'}))
    (tmp_path / "phase3/stage3/pnr").mkdir(parents=True, exist_ok=True)
    (tmp_path / "phase3/stage4/gds").mkdir(parents=True, exist_ok=True)
    # The current producer packages the post-route netlist, not a Verilog
    # interface invented from DEF. These capability-gap cases intentionally
    # omit STA inputs, so the timing model remains explicitly unmeasured.
    (tmp_path / f"phase3/stage3/pnr/{name}_pnr.v").write_text(
        f"module {name}(input clk, output [1:0] dout, inout vpwr, vgnd);\n"
        "  assign dout = {clk, clk};\nendmodule\n")
    if def_text is not None:
        (tmp_path / "phase3/stage3/pnr/routed.def").write_text(def_text)
    if gds is None:
        gds = build_gds(name, width_um=100.0, height_um=50.0)
    if gds is not None:
        (tmp_path / f"phase3/stage4/gds/{name}.gds").write_bytes(gds)
    return tmp_path


def run(project: Path, *extra):
    out = project / "gen.json"
    cp = subprocess.run(
        [sys.executable, str(PROG), str(project), "--json", str(out),
         "--pdk-name", "sky130A", *extra],
        capture_output=True, text=True, cwd=str(project))
    rec = json.loads(out.read_text()) if out.exists() else None
    return cp, rec


@pytest.fixture(autouse=True)
def _cwd_under_tmp(tmp_path, monkeypatch):
    """Pin every test's process cwd to a per-test tmp dir.

    Several tests here invoke `magic` (present in the pinned image). Magic's
    `lef write`/probe drops `<top>.lef` in the PROCESS cwd, and with pytest's
    cwd left at the plugin root that intermittently wrote `macro_a.lef` INTO
    the tree — a tracked-tree write `suite_write_guard` (and `git add -A`)
    would ship, MEASURED as
    `test_an_existing_kit_file_is_never_overwritten` on the shared session.
    Every path these tests pass is absolute (PROG, tmp_path projects), so the
    cwd is otherwise immaterial to them; anchoring it under tmp_path sends any
    relative tool artefact to the tree tmp_path already cleans up.
    """
    here = tmp_path / "_cwd"
    here.mkdir(exist_ok=True)
    monkeypatch.chdir(here)


# ───────────────────── the numbered refusals ───────────────────────────────

def test_no_def_is_refused_with_a_record(tmp_path):
    p = make_project(tmp_path, def_text=None)
    cp, rec = run(p)
    assert cp.returncode == 1
    assert rec["status"] == "REFUSED" and "no DEF" in rec["reason"]


def test_def_without_a_design_statement_is_refused(tmp_path):
    p = make_project(tmp_path, def_text=DEF_OK.replace("DESIGN macro_a ;", ""))
    cp, rec = run(p)
    assert cp.returncode == 1
    assert "DESIGN" in rec["reason"]


def test_no_signoff_gds_is_refused(tmp_path):
    p = make_project(tmp_path, gds=None)
    (p / "phase3/stage4/gds/macro_a.gds").unlink()
    cp, rec = run(p)
    assert cp.returncode == 1
    assert "sign-off GDS" in rec["reason"]


def test_gds_with_no_geometry_is_refused(tmp_path):
    p = make_project(tmp_path, gds=b"NOTAGDS!" * 64)
    cp, rec = run(p)
    assert cp.returncode == 1
    assert "no geometry" in rec["reason"]


def test_missing_route_declaration_is_refused_before_building_kit(tmp_path):
    import _tapeout_declaration as td
    project = make_project(tmp_path)
    (project / td.DECLARATION_REL).unlink()
    cp, rec = run(project)
    assert cp.returncode == 1
    assert rec['reason'] == 'IP_ROUTE_NOT_OWNER_DECLARED_HARDMACRO'
    assert not (project / 'phase3/stage4/hardmacro').exists()


def test_gds_top_cell_that_is_not_the_design_is_refused(tmp_path):
    """The abstracts would name a cell the layout does not contain."""
    p = make_project(tmp_path, gds=build_gds("some_other_cell"))
    cp, rec = run(p)
    assert cp.returncode == 1
    assert "does not contain" in rec["reason"]


def test_def_with_no_pins_is_refused(tmp_path):
    body = DEF_OK[:DEF_OK.index("PINS 5 ;")] + "END DESIGN\n"
    p = make_project(tmp_path, def_text=body)
    cp, rec = run(p)
    assert cp.returncode == 1
    assert "no PINS entry" in rec["reason"]
    # AND NOTHING WAS STAGED — a refusal must not leave a partial kit.
    assert not (p / "phase3/stage4/hardmacro").exists() or not list(
        (p / "phase3/stage4/hardmacro").iterdir())


def test_absent_magicrc_is_a_capability_gap_not_a_failure(tmp_path):
    """rc 2 — the capability is absent, which is not the design's fault and
    is not a success either."""
    empty = tmp_path / "no_pdk"
    empty.mkdir()
    p = make_project(tmp_path)
    cp, rec = run(p, "--pdk-root", str(empty))
    assert cp.returncode == 2
    assert rec["status"] == "SKIPPED_NO_CAPABILITY"
    assert "magicrc" in rec["reason"] or "magic" in rec["reason"]
    # the three views it CAN produce without Magic are still produced, and the
    # record says the LEF is not among them
    assert "macro_a.lef" not in rec["produced"]
    assert {"macro_a.gds", "macro_a.v", "macro_a.lib"} <= set(rec["produced"])


# ───────────────────── the views it emits ──────────────────────────────────

def test_interface_is_read_from_the_def_with_pg_classified(tmp_path):
    pins = mod.read_interface(DEF_OK)
    assert [p.name for p in pins] == ["clk", "dout[0]", "dout[1]",
                                      "vpwr", "vgnd"]
    assert [p.name for p in pins if p.is_pg] == ["vpwr", "vgnd"]
    assert [p.direction for p in pins][:2] == ["INPUT", "OUTPUT"]


def test_bus_range_is_derived_from_the_bits_the_def_carries():
    pins = mod.read_interface(DEF_OK)
    grouped = dict((b, r) for b, _d, r in mod.group_buses(pins))
    assert grouped["dout"] == (1, 0)
    assert grouped["clk"] is None


def test_verilog_view_omits_supplies_and_declares_the_bus(tmp_path):
    v = mod.emit_verilog("macro_a", mod.read_interface(DEF_OK))
    assert "module macro_a (" in v and "endmodule" in v
    assert "input wire clk" in v
    assert "output wire [1:0] dout" in v
    assert "vpwr" not in v.split("module")[1]     # not a PORT
    assert "vpwr, vgnd" in v                      # but NAMED in the header


def test_liberty_view_declares_the_interface_and_no_timing(tmp_path):
    lib = mod.emit_liberty("macro_a", mod.read_interface(DEF_OK))
    assert "cell (macro_a)" in lib
    assert "pg_pin (vpwr)" in lib and "pg_pin (vgnd)" in lib
    assert "bus (dout)" in lib and "pin (clk)" in lib
    # THE OMISSION IS DECLARED, not silent.
    assert "NO TIMING ARC IS DECLARED" in lib
    for forbidden in ("cell_rise", "cell_fall", "values ("):
        assert forbidden not in lib


def test_emitted_views_satisfy_the_gate_they_are_built_for(tmp_path):
    """The producer and the checker must agree about the convention: the
    Verilog view omits supplies and the Liberty declares them as pg_pins."""
    sys.path.insert(0, str(PROG.parent))
    import digital_hardmacro_check as gate

    pins = mod.read_interface(DEF_OK)
    from programs.tests._native_liberty_fixture import library
    model = library(mod.emit_liberty("macro_a", pins))
    cell = next(node for node in model.children if node.id == "cell")
    signal = {gate.base_name(name.strip('"')) for pin in cell.children
              if pin.id in ("pin", "bus") for name in pin.args}
    supplies = {name.strip('"') for pin in cell.children if pin.id == "pg_pin" for name in pin.args}
    ver = gate.parse_verilog(mod.emit_verilog("macro_a", pins))
    assert signal == {"clk", "dout"} == ver["ports"]
    assert supplies == {"vpwr", "vgnd"}


# ───────────────────── the Magic call, not Magic itself ────────────────────

def test_lef_tcl_follows_upstreams_shape(tmp_path):
    tcl = mod.build_lef_tcl("macro_a", "a.gds", "a.def", "out.lef",
                            full_lef=False, pinonly=False)
    # geometry from the GDS, PORTS from the DEF — the GDS-only route measured
    # 0 pins on a real signed-off design.
    assert "gds read a.gds" in tcl
    assert "def read a.def" in tcl
    assert tcl.index("gds read") < tcl.index("def read")
    # upstream's default abstraction knob
    assert "lef write out.lef -hide" in tcl


def test_lef_tcl_exposes_upstreams_two_other_knobs():
    full = mod.build_lef_tcl("m", "g", "d", "o", full_lef=True, pinonly=False)
    assert "-hide" not in full                    # MAGIC_WRITE_FULL_LEF
    pin = mod.build_lef_tcl("m", "g", "d", "o", full_lef=False, pinonly=True)
    assert "-hide" in pin and "-pinonly" in pin   # MAGIC_WRITE_LEF_PINONLY


def test_magic_abstract_frame_is_bound_to_complete_actual_gds_box():
    lef = """VERSION 5.7 ;
MACRO macro_a
  CLASS BLOCK ;
  FOREIGN macro_a ;
  ORIGIN 0.000 0.000 ;
  SIZE 100.000 BY 50.000 ;
  PIN clk
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER met2 ;
      RECT -1.000 -2.000 101.000 52.000 ;
    END
  END clk
END macro_a
"""
    bbox = (-3.25, -4.5, 104.75, 55.5)
    out, report = mod.align_lef_frame_to_gds(lef, "macro_a", bbox)

    import digital_hardmacro_check as gate
    parsed = gate.parse_lef(out, "macro_a")
    assert parsed["size"] == pytest.approx((108.0, 60.0))
    assert parsed["frame"][:2] == pytest.approx((-3.25, -4.5))
    assert parsed["origin_ll"] == pytest.approx((-3.25, -4.5))
    assert "RECT -1.000 -2.000 101.000 52.000" in out
    assert report["geometry_modified"] is False
    assert report["gds_bbox_um"] == list(bbox)


def test_frame_binding_refuses_foreign_macro_or_degenerate_gds_box():
    lef = "MACRO macro_a\n  ORIGIN 0 0 ;\n  SIZE 1 BY 1 ;\nEND macro_a\n"
    with pytest.raises(ValueError, match="LEF_MACRO_IDENTITY_INVALID"):
        mod.align_lef_frame_to_gds(lef, "other", (0.0, 0.0, 1.0, 1.0))
    with pytest.raises(ValueError, match="GDS_BBOX_INVALID"):
        mod.align_lef_frame_to_gds(lef, "macro_a", (0.0, 0.0, 0.0, 1.0))



@pytest.mark.parametrize("header, reason", [
    ("MACRO macro_a\nMACRO macro_a\n  SIZE 1 BY 1 ;\nEND macro_a\n", "MACRO_IDENTITY_INVALID"),
    ("MACRO macro_a\n  SIZE 1 BY 1 ;\n", "MACRO_UNTERMINATED"),
    ("MACRO macro_a\n  SIZE 1 BY 1 ;\n  SIZE 2 BY 2 ;\nEND macro_a\n", "FRAME_AMBIGUOUS"),
    ("MACRO macro_a\n  ORIGIN 0 0 ;\n  ORIGIN 1 1 ;\n  SIZE 1 BY 1 ;\nEND macro_a\n", "FRAME_AMBIGUOUS"),
    ("MACRO macro_a\n  ORIGIN 0 0 ;\nEND macro_a\n", "FRAME_AMBIGUOUS"),
])
def test_frame_binding_refuses_ambiguous_or_incomplete_lef_header(header, reason):
    with pytest.raises(ValueError, match=reason):
        mod.align_lef_frame_to_gds(header, "macro_a", (0.0, 0.0, 1.0, 1.0))


def test_frame_binding_changes_only_selected_macro_header():
    untouched = "MACRO other\n  ORIGIN 0 0 ;\n  SIZE 2 BY 2 ;\nEND other\n"
    lef = untouched + "MACRO macro_a\n\tSIZE 1 BY 1 ;\nEND macro_a\n"
    out, _ = mod.align_lef_frame_to_gds(lef, "macro_a", (-1.0, -2.0, 3.0, 4.0))
    assert out.startswith(untouched)
    assert "\tORIGIN 1.000000 2.000000 ;\n" in out
    assert "\tSIZE 4.000000 BY 6.000000 ;\n" in out


def test_a_pinless_abstract_is_never_staged(tmp_path, monkeypatch):
    """MEASURED: the GDS-only route produced an outline plus obstructions and
    zero PINs. That looks like a delivered view and is not one, so it is not
    left on disk.

    THE FAKE PATCHES THE SEAM THE CODE ACTUALLY LAUNCHES THROUGH, and it did
    not always. `write_lef_with_magic` used to launch magic with
    `subprocess.run`, which is what this test faked. It now goes through
    `_watchdog.run_supervised(..., popen_factory=...)` under the plugin-wide
    BLOCKING PROCESS POLICY, so `mod.subprocess.run` was never called and the
    fake intercepted nothing. The test then launched the REAL `magic`:

        host without magic : "magic did not complete: watchdog reported
                              launch_error after 0s"   -- red, every run
        host/image with it : magic actually runs on the fixture GDS

    Neither is this test's subject. It asserts what
    `write_lef_with_magic` does with a pin-less LEF, which is a decision made
    AFTER the tool returns; a unit test of that decision must not depend on
    whether an EDA binary is installed, and this one silently did. That is why
    the arm is faked at `run_supervised` and not at `subprocess.Popen`: the
    seam is the supervised call, and faking below it would leave the same
    dependency one layer down.
    """
    out = tmp_path / "macro_a.lef"

    def fake_supervised(cmd, **kw):
        # The recipe hands magic the tcl script inside its own work dir, so
        # the work dir is derivable from the command -- the fake does not need
        # the closure the real `popen_factory` carries.
        work = Path(cmd[-1]).parent
        (work / "macro_a.lef").write_text(
            "MACRO macro_a\n  SIZE 100 BY 50 ;\n  OBS\n    LAYER m1 ;\n"
            "      RECT 0 0 100 50 ;\n  END\nEND macro_a\n")
        return mod._watchdog.SupervisedResult(
            rc=0, out="", err="", outcome="natural", elapsed_s=0.0)

    monkeypatch.setattr(mod.shutil, "which", lambda _n: "/usr/bin/magic")
    monkeypatch.setattr(mod, "_magicrc_for", lambda _r: "/x/y.magicrc")
    monkeypatch.setattr(mod._watchdog, "run_supervised", fake_supervised)
    # The old seam, pinned shut. If the launch ever moves BACK to
    # `subprocess.run` this fails loudly instead of quietly running real magic
    # again -- the failure mode this arm just spent a red on.
    def _no_bare_run(*_a, **_k):                       # pragma: no cover
        raise AssertionError(
            "write_lef_with_magic launched through subprocess.run; the "
            "BLOCKING PROCESS POLICY seam is _watchdog.run_supervised and "
            "this test fakes that one")
    monkeypatch.setattr(mod.subprocess, "run", _no_bare_run)
    gds = tmp_path / "in.gds"
    gds.write_bytes(build_gds("macro_a"))
    dfp = tmp_path / "in.def"
    dfp.write_text(DEF_OK)

    ok, why = mod.write_lef_with_magic("macro_a", gds, dfp, out, "/pdk",
                                       False, False)
    assert ok is False
    assert "NO `PIN` block" in why
    assert not out.exists()


def test_an_existing_kit_file_is_never_overwritten(tmp_path):
    p = make_project(tmp_path)
    hm = p / "phase3/stage4/hardmacro"
    hm.mkdir(parents=True)
    (hm / "macro_a.v").write_text("// a human wrote this\nmodule macro_a();\n"
                                  "endmodule\n")
    empty = tmp_path / "no_pdk"
    empty.mkdir()
    _cp, rec = run(p, "--pdk-root", str(empty))
    assert "macro_a.v (already present)" in rec["skipped"]
    assert "a human wrote this" in (hm / "macro_a.v").read_text()


def test_the_record_names_the_abstraction_policy_it_used(tmp_path):
    p = make_project(tmp_path)
    empty = tmp_path / "no_pdk"
    empty.mkdir()
    _cp, rec = run(p, "--pdk-root", str(empty), "--pinonly")
    assert rec["lef_policy"]["pinonly"] is True
    assert rec["lef_policy"]["hide"] is True
    assert "lef.tcl" in rec["lef_policy"]["mirrors"]




# ───────────── the wiring: runner invokes it, the GATE never does ──────────

def _runner_src() -> str:
    return (PROG.parent / "phase3_one_shot_runner.py").read_text()


def test_the_runner_invokes_this_producer(tmp_path):
    """Declared in step 37.5ip's `programs:` and dispatched by the runner.

    Measured before this wiring existed:
    `test_matrix_d1_wiring.py::test_probe_declared_programs_array_orphans_are_pinned`
    reddened with `('37.5ip', 'digital_hardmacro_gen')` as a NEW orphan — a
    step advertising a program nothing runs.
    """
    src = _runner_src()
    assert "def step_digital_hardmacro_gen(" in src
    assert 'PROGRAMS_DIR / "digital_hardmacro_gen.py"' in src
    # THE CALL NOW CARRIES THE DESIGN'S PDK, and that is load-bearing rather
    # than cosmetic: without it the producer saw only `$PDK_ROOT` -- the PARENT
    # of every installed PDK in the shipped image -- and abstracted every design
    # against whichever technology sorted first. The `pdk` argument is what
    # makes the producer's refusal the exception instead of the rule.
    # AND THE CONTAINER THE TOOLS RUN IN. Every EDA step around this one is
    # dispatched into the container; this step is a plain host subprocess, so
    # without the container name the producer probes the one environment
    # magic is known not to be in and reports the tool absent.
    from _phase3_main_dispatch import guarded_producer_line
    assert guarded_producer_line("step_digital_hardmacro_gen",
                                 "digital_hardmacro_gen")


def test_the_gate_never_invokes_this_producer():
    """A8's rule, and the reason it is a rule.

    `flow_compliance_check` is the phase-2+3 acceptance auditor. A8's GDS
    producer was briefly wired into A8's own gate and that was withdrawn on
    2026-07-28 after the audit was measured creating the very `.gds` its next
    two clauses then read — a step certifying its own output.
    """
    gate_src = (PROG.parent / "digital_hardmacro_check.py").read_text()
    assert "digital_hardmacro_gen" not in gate_src
    yaml_src = (PROG.parent.parent / "flow"
                / "phase1_phase2_phase3.yaml").read_text()
    block = yaml_src[yaml_src.index("id: 37.5ip"):]
    block = block[:block.index("id: 37.5ic")]
    gate_clause = block[block.index("gate:"):]
    assert "digital_hardmacro_gen" not in gate_clause
    assert "digital_hardmacro_check" in gate_clause


def test_the_runner_step_never_fails_the_run(tmp_path, monkeypatch):
    """A producer refusal is the GATE's business, not the run's exit code."""
    sys.path.insert(0, str(PROG.parent))
    import phase3_one_shot_runner as runner

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, seen["rc"], "line one\n", "")

    # CZT-11 — the DISPATCHER moved, the assertions did not. This step
    # dispatches its producer through `_progress_run` (no wall clock)
    # instead of `subprocess.run(timeout=N)`, so a stub bound to
    # `subprocess.run` no longer intercepts anything and the real
    # producer runs. Retargeting the double is what keeps this test
    # measuring what it was written to measure.
    monkeypatch.setattr(runner._pr, "run", fake_run)
    # R-0915-85 — rc 1 (the producer RAN and declined) and rc 2 (it could not
    # be launched) were `SKIP` and `ENV_UNAVAILABLE`; both are NOT_MEASURED,
    # told apart by the reason, and the reason is asserted below.
    for rc, expect, reason in ((0, "PASS", ""),
                               (1, "NOT_MEASURED", "not_executed"),
                               (2, "NOT_MEASURED", "tool_absent")):
        seen["rc"] = rc
        res = runner.step_digital_hardmacro_gen(tmp_path)
        assert res.status == expect, (rc, res.status)
        assert (res.reason_class or "") == reason, (rc, res.reason_class)
        assert res.name == "digital_hardmacro_gen"
    # and it hands the producer the report path the flow names
    assert "--json" in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("--json") + 1].endswith(
        "reports/phase3/digital_hardmacro_gen.json")


# ───────── WHICH RAIL, from `USE` and never from `DIRECTION` ───────────────
# MEASURED end to end on a real signed-off run. A DEF declaring
# `VDD + USE POWER` and `VSS + USE GROUND` produced a Liberty declaring BOTH
# as `primary_power`: `pg_type` was derived from the DEF DIRECTION, which is
# INPUT/OUTPUT/INOUT and can never hold the token "GROUND", so the else-branch
# was unreachable and every supply pin this producer has ever emitted was a
# power rail. Two rails declared as one is the supply-domain merge that step
# 37.5ip's gate exists to refuse, and it was this flow writing it.

def test_the_ground_rail_is_declared_as_a_ground_rail(tmp_path):
    lib = mod.emit_liberty("macro_a", mod.read_interface(DEF_OK))
    assert "pg_pin (vgnd) { pg_type : primary_ground ; }" in lib
    assert "pg_pin (vpwr) { pg_type : primary_power ; }" in lib


def test_pg_type_follows_use_when_direction_says_otherwise(tmp_path):
    """The DEF DIRECTION is deliberately the OPPOSITE of the useful answer on
    both pins, so a pg_type read from DIRECTION cannot produce this result."""
    d = DEF_OK.replace("- vgnd + NET vgnd + DIRECTION INOUT + USE GROUND",
                       "- vgnd + NET vgnd + DIRECTION INPUT + USE GROUND")
    pins = mod.read_interface(d)
    assert [p.use for p in pins if p.name == "vgnd"] == ["GROUND"]
    assert "pg_pin (vgnd) { pg_type : primary_ground ; }" in \
        mod.emit_liberty("macro_a", pins)


def test_the_emitted_liberty_agrees_with_the_lef_about_which_rail(tmp_path):
    """The producer's own output must survive the gate clause that reads it —
    the same coupling `test_emitted_views_satisfy_the_gate_they_are_built_for`
    asserts for the pin SETS, now for the RAILS."""
    sys.path.insert(0, str(PROG.parent))
    import digital_hardmacro_check as gate

    pins = mod.read_interface(DEF_OK)
    from programs.tests._native_liberty_fixture import library
    model = library(mod.emit_liberty("macro_a", pins))
    cell = next(node for node in model.children if node.id == "cell")
    supplies = {pin.args[0].strip('"'): next(attribute.value.strip('"')
                for attribute in pin.children if attribute.id == "pg_type")
                for pin in cell.children if pin.id == "pg_pin"}
    assert supplies == {"vpwr": "primary_power", "vgnd": "primary_ground"}


# ══ THE LEF'S ENGLISH IS NOT THE LEF ══════════════════════════════════════
#
# `merge_duplicate_pin_declarations` is exempted from vibe-ic#712's polarity
# ratchet as a FORMAL GRAMMAR with no negation form. An anchoring argument has
# been wrong in this repo before, so the exemption is carried by a measurement
# and this is it: the only English in a LEF is a `#` comment, and no comment
# may move this function's answer.

_TWO_DECLARATIONS = (
    "MACRO spm\n"
    "  SIZE 100 BY 100 ;\n"
    "  PIN clk\n"
    "    DIRECTION INPUT ;\n"
    "    PORT\n"
    "      LAYER Metal3 ; RECT 1 1 2 2 ;\n"
    "    END\n"
    "  END clk\n"
    "  PIN clk\n"
    "    PORT\n"
    "      LAYER Metal2 ; RECT 3 3 4 4 ;\n"
    "    END\n"
    "  END clk\n"
    "END spm\n"
)


def _denial_tokens():
    import re as _re
    import _prose_polarity as PP
    toks = set()
    for attr in dir(PP):
        v = getattr(PP, attr)
        if hasattr(v, "pattern"):
            toks.update(_re.findall(r"[A-Za-z一-鿿]{2,}", v.pattern))
    return sorted(toks)


def test_no_denying_comment_moves_the_merge():
    from digital_hardmacro_gen import merge_duplicate_pin_declarations as M
    _ref_text, ref = M(_TWO_DECLARATIONS)
    tokens = _denial_tokens()
    assert len(tokens) >= 10, (
        "the denial vocabulary came back nearly empty, so this sweep would "
        "prove nothing: %r" % tokens)
    trials = moved = 0
    for tok in tokens:
        for payload in ("# PIN clk is %s declared here" % tok,
                        "  # %s: PIN clk" % tok,
                        "# %s MACRO spm" % tok,
                        "# END clk is %s the end" % tok):
            for pos in (1, 3, 8, 14):
                lines = _TWO_DECLARATIONS.splitlines(keepends=True)
                lines.insert(min(pos, len(lines)), payload + "\n")
                out, rep = M("".join(lines))
                trials += 1
                if rep["merged"] != ref["merged"] or payload not in out:
                    moved += 1
    assert trials >= 200, trials
    assert moved == 0, (
        "%d of %d denying comments moved the merge — the `_NOT_PROSE` "
        "exemption for this function is false and it must consult "
        "`_prose_polarity` instead" % (moved, trials))


def test_the_same_payload_as_CODE_does_move_the_answer():
    """THE CONTROL. Without it the zero above could be a fixture that cannot
    move, which would prove nothing about the grammar."""
    from digital_hardmacro_gen import merge_duplicate_pin_declarations as M
    _t, ref = M(_TWO_DECLARATIONS)
    lines = _TWO_DECLARATIONS.splitlines(keepends=True)
    lines.insert(8, "  PIN rst\n    DIRECTION INPUT ;\n  END rst\n")
    _out, rep = M("".join(lines))
    assert rep["pin_declarations"] == ref["pin_declarations"] + 1, (ref, rep)


@pytest.mark.parametrize("case", ["recorded", "wrong_module", "missing", "conflicting", "escape", "legacy"])
def test_characterise_uses_recorded_artifacts_not_module_stem(tmp_path, monkeypatch, case):
    """Physical module identity and producer artifact names are separate inputs."""
    pnr = tmp_path / "phase3/stage3/pnr"
    pnr.mkdir(parents=True)
    sp = tmp_path / "phase3/stage3/extracted/spef_corners"
    sp.mkdir(parents=True)
    reports = tmp_path / "reports/phase3"
    reports.mkdir(parents=True)
    liberty = tmp_path / 'input/pdk/liberty/ss.lib'
    liberty.parent.mkdir(parents=True)
    liberty.write_text('library (ss) { cell (INV) { area : 1; } }\n')
    stem = "macro_a" if case == "legacy" else "payload"
    module = "wrong_cell" if case == "wrong_module" else "macro_a"
    (pnr / f"{stem}_pnr.v").write_text(f"module {module}; endmodule\n")
    (pnr / "constraint.sdc").write_text("create_clock -period 10 clk\n")
    (sp / f"{stem}.max.spef").write_text('*SPEF "IEEE 1481-1998"\n*DESIGN "macro_a"\n')
    basis = "" if case == "legacy" else (
        f"STA_BASIS_NETLIST: {stem}_pnr.v\nSTA_BASIS_SPEF: {stem}.max.spef\n")
    if case == "conflicting":
        basis += "STA_BASIS_NETLIST: other_pnr.v\n"
    if case == "escape":
        basis = "STA_BASIS_NETLIST: ../payload_pnr.v\nSTA_BASIS_SPEF: payload.max.spef\n"
    (reports / "sta_mcorner_ocv.rpt").write_text(
        f"=== SETUP corner: process=SS liberty={liberty}, SPEF={stem}.max.spef ===\n"
        + basis + "STA_BASIS_CORNER: max\n"
        + "=== HOLD corner: process=FF liberty=/pdk/ff.lib, SPEF=payload.min.spef ===\n")
    if case == "missing":
        (pnr / f"{stem}_pnr.v").unlink()
    calls = []
    def fake_sta(argv, *args, **kwargs):
        tcl = Path(argv[-1].split()[-1])
        body = tcl.read_text()
        calls.append(body)
        assert f"read_verilog {pnr / (stem + '_pnr.v')}" in body
        assert f"read_spef {sp / (stem + '.max.spef')}" in body
        assert "link_design macro_a" in body
        command = next(line for line in body.splitlines()
                       if line.startswith('write_timing_model '))
        Path(command.split()[-1]).write_text('library (x) { cell (macro_a) { pin (q) { timing () {} } } }')
        return 0, "", ""
    monkeypatch.setattr(mod, "_sh", fake_sta)
    monkeypatch.setattr(mod.shutil, "which", lambda _: "/fixture/sta")
    text, rec = mod.characterise_liberty(tmp_path, "macro_a", "", tmp_path / "hm")
    if case in ("recorded", "legacy"):
        assert rec["characterised"] is True, rec
        assert text and len(calls) == 1
    else:
        assert text is None and rec["characterised"] is False, rec
        assert calls == [], "bad input must be refused before tool invocation"


@pytest.mark.parametrize("case", ["selected-reader", "malformed", "host-only", "missing-backend", "symlink"])
def test_host_existing_liberty_pg_uses_the_selected_native_reader(tmp_path, case):
    import importlib.util
    import os

    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is installed")
    container = os.environ.get("VIBEIC_TEST_DIGITAL_PG_CONTAINER")
    if not container:
        pytest.skip("requires an explicitly selected native test container")
    project = make_project(tmp_path / "project")
    folder = project / "phase3/stage4/hardmacro"
    folder.mkdir(parents=True)
    library = folder / "macro_a.lib"
    content = ("library (kit) { cell (macro_a) { "
               'pg_pin (vpwr) { pg_type : "primary_power"; } '
               "pg_pin (vgnd) { pg_type : primary_ground; } "
               "pg_pin (well_a) { pg_type : pwell; } "
               "pg_pin (well_b) { pg_type : nwell; } "
               "pg_pin (untyped) { } } }\n")
    if case == "malformed":
        content = "library (kit) { cell (macro_a) {\n"
    if case == "symlink":
        target = tmp_path / "external.lib"
        target.write_text(content)
        library.symlink_to(target)
    else:
        library.write_text(content)
    inspection = subprocess.run(["docker", "inspect", container],
                                check=True, capture_output=True, text=True)
    mounts = json.loads(inspection.stdout)[0]["Mounts"]
    assert not any(str(project).startswith(m["Source"] + "/")
                   or str(project) == m["Source"] for m in mounts)
    selected = "host" if case == "host-only" else (container + "-absent"
                                                    if case == "missing-backend" else container)
    cp, record = run(project, "--container", selected,
                     "--pdk-root", str(tmp_path / "absent-pdk"))
    (tmp_path / "argv.json").write_text(json.dumps(cp.args))
    (tmp_path / "stdout.log").write_text(cp.stdout)
    (tmp_path / "stderr.log").write_text(cp.stderr)
    (tmp_path / "exit.txt").write_text(str(cp.returncode) + "\n")
    assert record is not None, cp.stdout + cp.stderr
    assert library.read_bytes() == content.encode()
    assert cp.returncode == 2, cp.stdout + cp.stderr
    if case in ("selected-reader", "symlink"):
        assert record["interface"]["pre_existing_power_ground"]["macro_a.lib"] == {
            "vpwr": "POWER", "vgnd": "GROUND", "well_a": "GROUND",
            "well_b": "POWER", "untyped": ""}
        assert record["status"] != "ERROR", record
    else:
        assert record["status"] == "ERROR", record
        assert "native Liberty" in record["reason"]
        assert record["produced"] == []
        if case == "malformed":
            assert "Syntax error in liberty file" in record["reason"]
        elif case == "missing-backend":
            assert "workspace unavailable" in record["reason"]
        else:
            assert "host-only mode" in record["reason"]


def test_host_native_pg_staging_error_is_not_an_empty_supply_map(tmp_path, monkeypatch, capsys):
    import importlib.util
    import os

    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is installed")
    container = os.environ.get("VIBEIC_TEST_DIGITAL_PG_CONTAINER")
    if not container:
        pytest.skip("requires an explicitly selected native test container")
    project = make_project(tmp_path / "project")
    folder = project / "phase3/stage4/hardmacro"
    folder.mkdir(parents=True)
    (folder / "macro_a.lib").write_text(
        "library (kit) { cell (macro_a) { "
        "pg_pin(vpwr) {pg_type:primary_power;} "
        "pg_pin(vgnd) {pg_type:primary_ground;} } }\n")
    write_text = Path.write_text
    failures = []

    def deny_query_staging(path, *args, **kwargs):
        if path.name == ".stage_read_pg.py":
            failures.append(str(path))
            raise PermissionError("native query staging write denied")
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", deny_query_staging)
    report = project / "gen.json"
    command = [str(project), "--json", str(report), "--pdk-name", "sky130A",
               "--container", container, "--pdk-root", str(tmp_path / "absent-pdk")]
    rc = mod.main(command)
    captured = capsys.readouterr()
    (tmp_path / "argv.json").write_text(json.dumps(command))
    (tmp_path / "stdout.log").write_text(captured.out)
    (tmp_path / "stderr.log").write_text(captured.err)
    (tmp_path / "exit.txt").write_text(str(rc) + "\n")
    assert failures, "the actual native query staging write was not reached"
    assert report.exists(), captured.out + captured.err
    record = json.loads(report.read_text())
    assert rc == 2
    assert record["status"] == "ERROR", record
    assert "native Liberty" in record["reason"] and "staging write denied" in record["reason"]
    assert record["produced"] == []
