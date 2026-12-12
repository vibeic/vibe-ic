#!/usr/bin/env python3
"""An analog block had no route to a real abstract, and Phase 3 needs one.

MEASURED. `digital_hardmacro_gen` writes a REAL abstract by Magic through the
PDK's own magicrc, and makes a DEF a precondition — an analog block has none
and never will; it is drawn, not placed. The only other producer was the
runner's deterministic stub (a 100x100 LEF with no pins, and its own text says
so). So A8 sat at VACUOUS_PASS while OpenROAD refused the digital top with
`ORD-2013: LEF master <block> not found`. The capability was never absent:
`lef write -hide` reads the pins from the layout's own port labels.

chip/PDK-AGNOSTIC.
"""
from __future__ import annotations

import json
import hashlib
import _analog_a_check_common as content
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analog_a8_hardmacro_emit as E  # noqa: E402


def test_rails_and_signals_come_from_the_blocks_own_topology():
    topo = {"ports": ["vdd", "vss", "vin", "vout"],
            "rails": {"vdd": "vdd", "vss": "vss"}}
    assert E.block_ports(topo) == (["vdd", "vss"], ["vin", "vout"])


def test_a_block_that_names_its_rails_differently_needs_no_change_here():
    topo = {"ports": ["avdd", "agnd", "sig"],
            "rails": {"vdd": "avdd", "vss": "agnd"}}
    assert E.block_ports(topo) == (["avdd", "agnd"], ["sig"])


def test_ports_with_no_declared_rails_are_all_signals():
    assert E.block_ports({"ports": ["a", "b"]}) == ([], ["a", "b"])


def test_the_lef_tcl_writes_the_abstract_form():
    tcl = E.build_lef_tcl("blk", "/x/blk.gds", "/x/blk.lef")
    assert "gds read /x/blk.gds" in tcl
    assert "load blk" in tcl
    # `-hide` IS the abstract; without it Magic writes the full geometry and
    # the "abstract" is the implementation again.
    assert "lef write /x/blk.lef -hide" in tcl


def test_the_interface_verilog_declares_every_port_and_marks_no_direction():
    v = E.interface_verilog("blk", ["vdd", "vss"], ["vin", "vout"])
    for p in ("vdd", "vss", "vin", "vout"):
        assert f"inout {p};" in v
    assert "module blk (" in v and "endmodule" in v
    # the A8 gate refuses a file that calls itself a stub, and rightly: an
    # interface is not a behavioural model and must not pretend to be one.
    for marker in ("behavioral stub", "placeholder hardmacro",
                   "do not tape out", "ai_authored_methodology_stub"):
        assert marker not in v.lower()
    assert len(v.encode()) >= 150


def test_the_interface_liberty_declares_pg_pins_and_no_timing_arc():
    lib = E.interface_liberty("blk", ["vdd", "vss"], ["vin", "vout"])
    assert 'pg_pin (vdd)' in lib and 'primary_power' in lib
    assert 'pg_pin (vss)' in lib and 'primary_ground' in lib
    assert 'pin (vin)' in lib and 'is_analog : true' in lib
    # An analog macro has no arc to declare at this level, and inventing one
    # would be a lie a signoff tool would then act on.
    assert "timing" not in lib.replace("interface_timing", "")
    assert len(lib.encode()) >= 200


def test_the_technology_is_read_from_the_layout_that_was_drawn(tmp_path: Path):
    """The abstract has to be written by the technology the layout was DRAWN
    in, and the layout says which that is on line 2 of every .mag Magic
    writes. Picking "the only PDK installed" is not available: a full EDA
    image installs several (four, on the pinned one)."""
    d = tmp_path / "b"
    d.mkdir()
    (d / "layout.mag").write_text("magic\ntech some-tech\nmagscale 1 2\n")
    assert E.layout_tech(d) == "some-tech"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert E.layout_tech(empty) is None
    nomag = tmp_path / "nomag"
    nomag.mkdir()
    (nomag / "x.mag").write_text("magic\ntimestamp 1\n")
    assert E.layout_tech(nomag) is None


def test_a_missing_gds_is_a_named_refusal_not_a_stub(tmp_path: Path):
    p = tmp_path / "proj"
    (p / "phase3" / "analog" / "ldo").mkdir(parents=True)
    r = E.emit_block(p, "ldo", "", "/nowhere")
    assert r["emitted"] is False and r["rc"] == 1
    assert "GDS" in r["reason"]


def test_block_names_come_from_the_shared_loader(tmp_path: Path):
    """A block-list entry is a dict (name + spec + evidence), not a string.
    Rolling a reader here cost a run: `str(entry)` became a 2 KB path the
    filesystem refused with "File name too long" — a refusal that reads like a
    design problem and is a parser problem."""
    p = tmp_path / "proj"
    a = p / "phase3" / "analog"
    a.mkdir(parents=True)
    (a / "analog_block_list.json").write_text(json.dumps(
        {"blocks": [{"name": "ldo", "spec": {"specs": [1, 2, 3]}},
                    "delta_sigma"]}))
    assert sorted(E.declared_blocks(p)) == ["delta_sigma", "ldo"]


# ---------------------------------------------------------------------------
# An abstract whose obstruction abuts its pins has no pin access.
#
# MEASURED: `lef write -hide` tiles the macro's internal metal as OBS right up
# to each pin — the cut-out around one pin was the pin rectangle plus 0.1 um,
# which is less than a via. OpenROAD's detailed router refused all seven macro
# instances with `DRT-0073 No access point for <inst>/<pin>`, AFTER floorplan,
# PDN, CTS and global route had all completed. Magic's own `-pinonly` is not
# the remedy: it shrinks the pin to a 0.1 x 0.3 um sliver and still writes the
# obstruction.
# ---------------------------------------------------------------------------

_LEF = """MACRO blk
  CLASS BLOCK ;
  SIZE 10.000 BY 10.000 ;
  PIN p
    PORT
      LAYER Metal2 ;
        RECT 4.000 4.000 5.000 4.300 ;
    END
  END p
  OBS
      LAYER Metal2 ;
        RECT 0.000 0.000 10.000 10.000 ;
      LAYER Metal3 ;
        RECT 0.000 0.000 10.000 10.000 ;
  END
END blk
"""


def test_the_halo_is_cut_only_from_the_pins_own_layer():
    out, n = E.carve_pin_access(_LEF, 0.5)
    assert n == 1
    m2 = out.split("LAYER Metal2 ;")[2].split("LAYER Metal3")[0]
    rects = [tuple(float(v) for v in r)
             for r in E._RECT_RE.findall(m2)]
    # the original single rect is gone, replaced by pieces around the halo
    assert (0.0, 0.0, 10.0, 10.0) not in rects
    assert len(rects) == 4
    # nothing covers the halo any more
    for (x1, y1, x2, y2) in rects:
        assert not (x1 < 5.5 and x2 > 3.5 and y1 < 4.8 and y2 > 3.5)
    # the OTHER layer is untouched — the obstruction is real blockage and
    # dropping it is how a clean-looking die gets coupling nobody modelled
    m3 = out.split("LAYER Metal3 ;")[1]
    assert "RECT 0.000 0.000 10.000 10.000 ;" in m3


def test_rect_minus_is_exact_on_every_side():
    a = (0.0, 0.0, 10.0, 10.0)
    assert E._rect_minus(a, (20.0, 20.0, 30.0, 30.0)) == [a]      # disjoint
    assert E._rect_minus(a, (-1.0, -1.0, 11.0, 11.0)) == []       # covered
    left = E._rect_minus(a, (5.0, -1.0, 11.0, 11.0))
    assert left == [(0.0, 0.0, 5.0, 10.0)]


def test_the_carve_default_did_not_move_on_a_refuted_hypothesis():
    """The carve was suspected of causing thousands of Magic `Illegal overlap
    between obsmN and metalN` entries (which abort LVS). MEASURED with it
    fully OFF: 3,719 entries against 3,716 with it on. Not the cause — so the
    default stays where the best measured die was produced, and the knob
    stays available for a caller who wants the whole obstruction back."""
    import inspect
    src = inspect.getsource(E)
    assert 'A8_PIN_ACCESS_CLEARANCE_UM", "0.6"' in src
    # …and 0 must still mean "do not carve at all"
    assert "if halo <= 0" in src


def test_a_lef_with_no_pins_is_returned_unchanged():
    out, n = E.carve_pin_access("MACRO blk\n  OBS\n  END\nEND blk\n", 0.5)
    assert n == 0


# ---------------------------------------------------------------------------
# vibe-ic#2010 items 4 and 8 — the Magic run is supervised, the report atomic.
# ---------------------------------------------------------------------------

def test_a_marked_exec_is_routed_through_the_shared_watchdog(monkeypatch):
    """Item 8 (watchdog compliance). `_docker_exec(..., marker=)` delegates to
    `_docker_watchdog.run_docker_supervised` with THIS module's raw exec
    injected — the same shape `design_one_shot_runner` uses — and a call
    without a marker stays a short bounded probe."""
    import _docker_watchdog as _dw
    seen = {}

    def fake(container, cmd, marker, *, docker_exec_raw, log_path=None, **kw):
        seen.update(container=container, cmd=cmd, marker=marker,
                    raw=docker_exec_raw)
        return 0, "supervised", ""

    monkeypatch.setattr(_dw, "run_docker_supervised", fake)
    assert E._docker_exec("c", "magic -dnull x.tcl", marker="x.tcl") == (0, "supervised", "")
    assert seen["marker"] == "x.tcl" and seen["raw"] is E._docker_exec_raw
    # no marker -> the raw probe (host shell when container is '')
    rc, out, _ = E._docker_exec("", "echo probe")
    assert rc == 0 and out.strip() == "probe" and seen["cmd"] == "magic -dnull x.tcl"


def test_the_lef_write_carries_a_marker_from_its_own_argv(tmp_path: Path,
                                                          monkeypatch):
    """The long tool run in `emit_block` names its script as the marker, so
    the watchdog can find the process it supervises in the container's own
    process table."""
    p = tmp_path / "proj"
    b = p / "phase3" / "analog" / "blk"
    b.mkdir(parents=True)
    (b / "blk.gds").write_bytes(b"\x00" * 16)
    (b / "blk.mag").write_text("magic\ntech sometech\n")
    (b / "topology.json").write_text(json.dumps(
        {"ports": ["vdd", "vss", "vin"], "rails": {"p": "vdd", "n": "vss"}}))
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/x.magicrc")
    monkeypatch.setattr(E, "load_native_measurement", lambda *a, **k: ({
        "measurement_basis": "delivered_a3_testbench_op",
        "liberty_value": 1.0,
        "liberty_power_unit": "1uW",
        "metric": "cell_leakage_power",
        "value": 1.0,
        "unit": "uW",
        "source_netlist": "phase3/analog/blk/post_layout_extracted.spice",
        "native_log": "phase3/analog/blk/a8_native_measurement.ngspice.log",
        "simulator": "ngspice-47",
        "native_binary": {"path": "/usr/bin/ngspice",                           "selection": "discovered"},
    }, ""))
    monkeypatch.setattr(E, "_selected_native_binary", lambda *a, **k: (
        {"path": "/usr/bin/ngspice",          "selection": "discovered"}, ""))
    calls = []

    def fake_exec(container, cmd, timeout=900, *, marker=None, log_path=None):
        calls.append({"cmd": cmd, "marker": marker})
        hdir = p / "phase3" / "analog" / "hardmacro" / "blk"
        output = Path(re.search(r"(?m)^lef write (.+) -hide$", (hdir / marker).read_text()).group(1))
        assert output.is_file() and output.read_bytes() == b""
        assert output != hdir / "blk.lef"
        output.write_text(
            "MACRO blk\n  PIN vdd\n    USE POWER ;\n  END vdd\nEND blk\n")
        return 0, "", ""

    monkeypatch.setattr(E, "_docker_exec", fake_exec)
    r = E.emit_block(p, "blk", "c", "/pdk")
    assert r["emitted"] is True, r
    hdir = p / "phase3/analog/hardmacro/blk"
    assert all((hdir / ("blk" + suffix)).is_file() for suffix in (".lef", ".lib", ".gds", ".v"))
    assert r["characterization_scope"]["timing_arcs"] == "NOT_MEASURED"
    assert r["characterization_scope"]["full_timing_characterization"] is False
    long_runs = [c for c in calls if "magic" in c["cmd"]]
    assert long_runs and all(c["marker"] and c["marker"] in c["cmd"]
                             for c in long_runs), calls


def test_the_json_report_is_written_atomically(tmp_path: Path, monkeypatch):
    """Item 4 (declared reports are written atomically)."""
    import _atomic_artefact as _aa
    p = tmp_path / "proj"
    a = p / "phase3" / "analog"
    a.mkdir(parents=True)
    (a / "analog_block_list.json").write_text(json.dumps({"blocks": ["blk"]}))
    monkeypatch.setattr(E, "emit_block", lambda *a, **k: {
        "block": "blk", "emitted": True, "rc": 0, "lef_bytes": 1, "pins": 1})
    out = tmp_path / "r" / "a8.json"
    out.parent.mkdir()
    assert E.main([str(p), "--json", str(out)]) == 0
    assert json.loads(out.read_text())["blocks"][0]["block"] == "blk"
    assert not [f for f in out.parent.iterdir() if _aa.is_temp_artefact(f)]


# ---------------------------------------------------------------------------
# A SUPPLY PIN WITH NO `USE` IS A SIGNAL PIN.
#
# `lef write` emits every pin the same way — no DIRECTION, no USE — so a hard
# macro's supplies arrive at the digital flow as ordinary signals. `pdngen`
# then does not know the macro has a power connection to make and plans the
# grid as though the macro's area were free silicon.
# ---------------------------------------------------------------------------

_PG_LEF = """MACRO blk
  PIN vdd
    PORT
      LAYER Metal3 ;
        RECT 0 0 1 1 ;
    END
  END vdd
  PIN vss
    PORT
    END
  END vss
  PIN sig
    PORT
    END
  END sig
END blk
"""


def test_the_declared_rails_become_pg_pins():
    out, n = E.annotate_pg_pins(_PG_LEF, {"vdd": "vdd", "vss": "vss"})
    assert n == 2
    vdd = out.split("PIN vdd")[1].split("END vdd")[0]
    vss = out.split("PIN vss")[1].split("END vss")[0]
    sig = out.split("PIN sig")[1].split("END sig")[0]
    assert "USE POWER ;" in vdd and "DIRECTION INOUT ;" in vdd
    assert "USE GROUND ;" in vss
    # a signal pin is untouched
    assert "USE" not in sig and "DIRECTION" not in sig
    # the geometry is untouched
    assert "RECT 0 0 1 1 ;" in out


def test_the_design_names_its_own_rails():
    """The ROLE is the design's vocabulary; the NET is whatever this block
    calls it. A design that names its supply `avdd` is served by its own
    declaration and no supply name is hard-coded in the producer."""
    lef = _PG_LEF.replace("PIN vdd", "PIN avdd").replace(
        "END vdd", "END avdd")
    out, n = E.annotate_pg_pins(lef, {"vdd": "avdd", "vss": "vss"})
    assert n == 2
    assert "USE POWER ;" in out.split("PIN avdd")[1].split("END avdd")[0]


def test_a_role_the_table_cannot_place_is_left_alone():
    out, n = E.annotate_pg_pins(_PG_LEF, {"bias": "vdd"})
    assert n == 0 and out == _PG_LEF


def test_no_rails_declared_is_a_no_op():
    out, n = E.annotate_pg_pins(_PG_LEF, {})
    assert n == 0 and out == _PG_LEF


def _write_native_measurement_fixture(tmp_path: Path, *, value=0.5,
                                       unit="mW", declared_ports=None):
    project = tmp_path / "proj"
    b = project / "phase3" / "analog" / "blk"
    b.mkdir(parents=True)
    (project / "phase3" / "analog" / "analog_block_list.json").write_text(json.dumps({"blocks": ["blk"]}))
    (b / "layout.mag").write_text("magic\ntech sky130A\n")
    (b / "blk.gds").write_bytes(b"unit-native-gds")
    ports = ["vdd", "vss", "vin", "vout"]
    extracted_ports = ports if declared_ports is None else declared_ports
    (b / "post_layout_extracted.spice").write_text(".subckt blk " + " ".join(extracted_ports) + "\n.ends blk\n")
    power_w = value if isinstance(value, bool) else value * {"W": 1, "mW": 1e-3, "uW": 1e-6, "nW": 1e-9, "pW": 1e-12}[unit]
    (b / "a8_native_measurement.ngspice.log").write_text(f"ngspice native OP\npwr = {power_w}\n")
    topo = {"ports": ports, "rails": {"vdd": "vdd", "vss": "vss"}}
    (b / "topology.json").write_text(json.dumps(topo))
    rec = {"status": "MEASURED", "block": "blk", "metric": "cell_leakage_power", "value": value,
           "unit": unit, "source_netlist": "phase3/analog/blk/post_layout_extracted.spice",
           "native_log": "phase3/analog/blk/a8_native_measurement.ngspice.log"}
    (b / E._A8_MEASUREMENT).write_text(json.dumps(rec))
    return project, b, topo


def _select_fixture_binary(monkeypatch):
    monkeypatch.setattr(E, "_selected_native_binary", lambda *a, **k: (
        {"path": "/usr/bin/ngspice",          "selection": "discovered"}, ""))
    # LEF transport tests consume an already characterized current cache.
    read = E.load_native_measurement
    def current(*args, **kwargs):
        measurement, why = read(*args, **kwargs)
        if measurement is not None:
            measurement = dict(measurement, measurement_basis="delivered_a3_testbench_op")
        return measurement, why
    monkeypatch.setattr(E, "load_native_measurement", current)


def test_missing_native_measurement_refuses_before_magic(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    (b / E._A8_MEASUREMENT).unlink()
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is None and "native measurement is unavailable" in why








def test_native_measurement_uses_the_native_log_power(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path, value=0.0009, unit="W")
    (b / "a8_native_measurement.ngspice.log").write_text("pwr = 0.0005\n")
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is not None, why
    assert got["value"] == pytest.approx(0.0005)
    assert got["liberty_value"] == pytest.approx(500)


@pytest.mark.parametrize("value,unit", [
    (0.0005, "W"), (0.5, "mW"), (500, "uW"),
    (500000, "nW"), (500000000, "pW"),
])
def test_native_measurement_units_preserve_matching_positive(tmp_path: Path,
                                                             value, unit):
    project, b, topo = _write_native_measurement_fixture(
        tmp_path, value=value, unit=unit)
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is not None, why
    assert got["liberty_value"] == pytest.approx(500)


def test_loader_rejects_wrong_extraction_top_even_with_current_hash(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    net = b / "post_layout_extracted.spice"
    net.write_text(".subckt wrong_block vdd vss vin vout\n.ends wrong_block\n")
    path = b / E._A8_MEASUREMENT
    rec = json.loads(path.read_text())
    path.write_text(json.dumps(rec))
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is None and "exact declared top-cell" in why





def test_declared_a3_design_content_is_read_by_a8(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    (b / "spec.json").write_text(json.dumps({"block": "blk", "interface": {
        "pins": [{"name": pin} for pin in topo["ports"]]}}))
    (b / "blk.sp").write_text(".subckt blk vdd vss vin vout\n.ends blk\n")
    (b / "netlist_provenance.json").write_text(json.dumps({"block": "blk", "_provenance": {
        "design_content": "structure_and_geometry"}}))
    measured, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert measured is not None, why
    assert content.hardmacro_content(b).klass == content.CONTENT_DESIGN_BOUND


def test_missing_declared_a3_subject_does_not_invent_design_scope(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    measurement, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert measurement is not None, why
    assert content.hardmacro_content(b).klass == content.CONTENT_UNDISCLOSED


def test_extraction_requires_exact_declared_top_cell(tmp_path: Path,
                                                    monkeypatch):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    (b / E._A8_MEASUREMENT).unlink()
    monkeypatch.setattr(E, "layout_tech", lambda _b: "sky130A")
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/sky130A.magicrc")
    monkeypatch.setattr(E, "_native_ngspice_binary",
                        lambda *a, **k: ("/usr/bin/ngspice", ""))
    monkeypatch.setattr(E._mx, "build_extraction_tcl",
                        lambda *a, **k: "extract")

    def fake_exec(container, cmd, timeout=900, *, marker=None, log_path=None):
        if "magic" in cmd:
            stage = b / ".a8_native_stage"
            stage.mkdir(parents=True, exist_ok=True)
            (stage / "blk_extracted.spice").write_text(
                ".subckt wrong_block vdd vss vin vout\n.ends wrong_block\n")
            return 0, "Cell wrong_block read from current working directory\n", ""
        raise AssertionError("ngspice must not run after wrong top-cell refusal")

    monkeypatch.setattr(E, "_docker_exec", fake_exec)
    rec, why = E._native_measurement_produce(
        project, "blk", "container", "/pdk", b / "blk.gds", topo)
    assert rec is None and "exact declared top-cell" in why
    assert not (b / E._A8_MEASUREMENT).exists()


def test_nonpositive_native_measurement_refuses(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path, value=0.0)
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is None and "finite and positive" in why


def test_native_measurement_emits_non_degenerate_leakage_liberty(tmp_path: Path,
                                                                  monkeypatch):
    project, b, _topo = _write_native_measurement_fixture(tmp_path)
    _select_fixture_binary(monkeypatch)
    lef = """MACRO blk
  PIN vdd
    PORT
      LAYER Metal3 ; RECT 0 0 1 1 ;
    END
  END vdd
  PIN vss
    PORT
      LAYER Metal3 ; RECT 1 0 2 1 ;
    END
  END vss
  PIN vin
    PORT
      LAYER Metal3 ; RECT 2 0 3 1 ;
    END
  END vin
  PIN vout
    PORT
      LAYER Metal3 ; RECT 3 0 4 1 ;
    END
  END vout
  SIZE 4 BY 4 ;
END blk
"""
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/sky130A.magicrc")

    def fake_exec(container, cmd, timeout=900, *, marker=None, log_path=None):
        h = project / "phase3/analog/hardmacro/blk"
        output = Path(re.search(r"(?m)^lef write (.+) -hide$", (h / marker).read_text()).group(1))
        output.write_text(lef)
        return 0, "A8_LEF_OK", ""

    monkeypatch.setattr(E, "_docker_exec", fake_exec)
    result = E.emit_block(project, "blk", "container", "/pdk")
    assert result["emitted"] is True, result
    lib = (project / "phase3/analog/hardmacro/blk/blk.lib").read_text()
    assert "cell_leakage_power : 500;" in lib
    assert "cell_rise" not in lib and "cell_fall" not in lib
    measured, why = E.load_native_measurement(project, "blk", b / "blk.gds", _topo)
    assert measured is not None, why
    assert measured["metric"] == "cell_leakage_power"


def test_missing_measurement_uses_ordinary_producer_path(tmp_path: Path,
                                                         monkeypatch):
    project, b, _topo = _write_native_measurement_fixture(tmp_path)
    (b / E._A8_MEASUREMENT).unlink()
    produced = {
        "liberty_value": 500.0,
        "liberty_power_unit": "1uW",
        "metric": "cell_leakage_power",
        "value": 0.0005,
        "unit": "W",
        "source_netlist": "phase3/analog/blk/post_layout_extracted.spice",
        "native_log": "phase3/analog/blk/a8_native_measurement.ngspice.log",
        "simulator": "ngspice-47",
    }
    calls = []
    reads = iter([(None, "missing"), (produced, "")])
    monkeypatch.setattr(E, "load_native_measurement",
                        lambda *a, **k: next(reads))
    monkeypatch.setattr(E, "_native_measurement_produce",
                        lambda *a, **k: (calls.append(a[1]) or (produced, "")))
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/sky130A.magicrc")

    lef = """MACRO blk
  PIN vdd
    PORT
      LAYER Metal3 ; RECT 0 0 1 1 ;
    END
  END vdd
  PIN vss
    PORT
      LAYER Metal3 ; RECT 1 0 2 1 ;
    END
  END vss
  PIN vin
    PORT
      LAYER Metal3 ; RECT 2 0 3 1 ;
    END
  END vin
  PIN vout
    PORT
      LAYER Metal3 ; RECT 3 0 4 1 ;
    END
  END vout
  SIZE 4 BY 4 ;
END blk
"""

    def fake_exec(container, cmd, timeout=900, *, marker=None, log_path=None):
        h = project / "phase3/analog/hardmacro/blk"
        output = Path(re.search(r"(?m)^lef write (.+) -hide$", (h / marker).read_text()).group(1))
        output.write_text(lef)
        return 0, "A8_LEF_OK", ""

    monkeypatch.setattr(E, "_docker_exec", fake_exec)
    result = E.emit_block(project, "blk", "container", "/pdk")
    assert result["emitted"] is True, result
    assert calls == ["blk"]


def test_declared_port_mismatch_is_not_aliased(tmp_path: Path):
    project, b, topo = _write_native_measurement_fixture(tmp_path,
                                                         declared_ports=[
                                                             "IOVDD", "VSS",
                                                             "VREF", "VOUT"])
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is None and "interface wrapper" in why


def _source_power_fixture(tmp_path, monkeypatch, *, native_rc=0, diagnostic=""):
    """Neutral wiring control; transport values are not native qualification."""
    project, b, _old = _write_native_measurement_fixture(tmp_path)
    (b / E._A8_MEASUREMENT).unlink()
    topo = {"ports": ["vp", "vn", "control", "out"], "rails": {"vdd": "vp", "vss": "vn"}}
    (b / "topology.json").write_text(json.dumps(topo))
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"instances": [{
        "name": "U0", "block_type": "blk", "ports": [
            {"name": "vp", "type": "power", "direction": "input"},
            {"name": "vn", "type": "ground", "direction": "inout"},
            {"name": "control", "type": "analog", "direction": "input"},
            {"name": "out", "type": "analog", "direction": "output"}]}]}))
    bindings = []
    for filename, section in (("device.lib", "nom"), ("passive.lib", "rnom"), ("capacitive.lib", "cnom")):
        model = b / filename
        model.write_text(f".lib {section}\n* source-owned neutral model\n.endl {section}\n")
        bindings.append(f".lib {filename} {section}")
    (b / "blk.sp").write_text("\n".join(bindings + [".subckt blk vp vn control out", "R1 vp out 11k", ".ends blk", ""]))
    (b / "tb_blk.sp").write_text(
        '* delivered source conditions\n.include blk.sp\nVMAIN vp vn 2.3\nVZERO vn 0 0\n'
        'VREF control vn 0.4\nXDUT vp vn control out blk\nRLOAD out vn 7k\n'
        '.control\ntran 1n 1u\n.endc\n.end\n')
    monkeypatch.setattr(E, "magicrc_for", lambda *a: "/pdk/neutral.magicrc")
    monkeypatch.setattr(E, "_native_ngspice_binary", lambda *a: ("/usr/bin/ngspice", ""))
    def native(container, cmd, timeout=900, *, marker=None, log_path=None):
        if marker == "a8_extract.tcl":
            (b / ".a8_native_stage/blk_extracted.spice").write_text(
                '.subckt blk vp vn control out\nR1 vp out 11k\n.ends blk\n')
            return 0, "neutral extraction transport", ""
        if marker == "a8_native_measurement.sp":
            (b / "a8_native_ngspice.log").write_text(diagnostic + "idd = 0.0002\npwr = 0.00046\n")
            return native_rc, "", ""
        raise AssertionError(cmd)
    monkeypatch.setattr(E, "_docker_exec", native)
    return project, b, topo


def test_delivered_measurement_deck_ignores_prose_comments(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    template = b / "tb_blk.sp"
    template.write_text(template.read_text() + "\n* not VFAKE vp vn PWL(0 0 1n 99)\n")
    rec, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo)
    assert rec is not None, why
    deck = (b / "a8_native_measurement.sp").read_text()
    assert "VFAKE" not in deck
    assert "VMAIN vp vn 2.3" in deck


def test_current_native_op_preserves_all_models_sources_and_loads(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    rec, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo)
    assert rec is not None, why
    deck = (b / "a8_native_measurement.sp").read_text()
    assert all(binding in deck for binding in (".lib device.lib nom", ".lib passive.lib rnom", ".lib capacitive.lib cnom"))
    assert "VMAIN vp vn 2.3" in deck and "VREF control vn 0.4" in deck
    assert "gminsteps" not in deck
    assert "RLOAD out vn 7k" in deck
    connected = re.search(r"(?m)^XU (\S+) (\S+) (\S+) (\S+) blk$", deck).groups()
    assert connected[2] == "control"
    assert all(actual != original for actual, original in zip(connected, topo["ports"]) if original != "control")
    assert "i(VMAIN)" not in deck and "i(V_A8_supply_0)" in deck
    assert "tran 1n 1u" not in deck and "*1.2" not in deck
    assert len(rec["model_bindings"]) == 3
    assert rec["measured_current_a"] == pytest.approx(0.0002)
    loaded, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert loaded is not None, why
    assert loaded["liberty_value"] == pytest.approx(460)


@pytest.mark.parametrize("native_rc,diagnostic", [(1, "unknown subckt\n"), (0, "Error: unresolved passive model\n")])
def test_current_native_failure_cannot_publish_plausible_power(tmp_path, monkeypatch, native_rc, diagnostic):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch, native_rc=native_rc, diagnostic=diagnostic)
    rec, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo)
    assert rec is None and "ngspice rc=" in why
    assert not (b / E._A8_MEASUREMENT).exists()


def test_native_residual_failure_cannot_publish_plausible_power(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch,
        diagnostic=";;RESIDUAL_FAIL node=rail err=1.2 unit=V tol=1e-06 strict=0\n")
    rec, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo)
    assert rec is None and "invalid operating point (RESIDUAL_FAIL)" in why
    assert not (b / E._A8_MEASUREMENT).exists()


@pytest.mark.parametrize("native_rc,diagnostic", [
    (0, ";;RESIDUAL_FAIL node=out err=5.01e-06 unit=A tol=1e-06 strict=0\n"),
    (1, "Error: operating point did not converge\n"),
])
def test_unavailable_native_measurement_remains_unmeasured_through_views(
        tmp_path, monkeypatch, native_rc, diagnostic):
    import analog_native_flow as native
    project, b, _ = _source_power_fixture(
        tmp_path, monkeypatch, native_rc=native_rc, diagnostic=diagnostic)
    monkeypatch.setattr(E, "_selected_native_binary", lambda *a, **k: (
        {"path": "/usr/bin/ngspice", "selection": "discovered"}, ""))
    emitted = E.emit_block(project, "blk", "", "/pdk")
    assert (b / "a8_native_ngspice.log").is_file()
    assert diagnostic in (b / "a8_native_ngspice.log").read_text()
    assert emitted["rc"] == 2, emitted
    assert not emitted["emitted"] and "ordinary native producer" in emitted["reason"]
    assert not (b / E._A8_MEASUREMENT).exists()
    def run(program, argv):
        return {"returncode": emitted["rc"] if program == "analog_a8_hardmacro_emit.py" else 0}
    result = native._views("A17", project, {"name": "blk"}, {"container": "native"}, run)
    assert result["status"] == "NOT_MEASURED", result
    assert result["outputs"] == []


def test_receipt_consumer_refuses_native_residual_even_when_power_matches(tmp_path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    path = b / E._A8_MEASUREMENT
    rec = json.loads(path.read_text())
    log = project / rec["native_log"]
    log.write_text(log.read_text() + ";;RESIDUAL_FAIL node=rail err=1 unit=V tol=1e-06 strict=0\n")
    path.write_text(json.dumps(rec))
    loaded, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert loaded is None and "invalid operating point" in why


@pytest.mark.parametrize("positive,negative,expected", [
    ("vp", "0", "v(vp)"), ("0", "vn", "(-v(vn))"),
    ("vp", "vn", "(v(vp)-v(vn))"), ("0", "0", "0")])
def test_native_control_voltage_handles_ground_without_a_vector_zero(positive, negative, expected):
    assert E._terminal_voltage_expression(positive, negative) == expected








def test_native_op_uses_declared_poweron_plateau_without_transient(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb = b / "tb_blk.sp"
    tb.write_text(tb.read_text().replace("VMAIN vp vn 2.3", "VMAIN vp vn pwl(0 0 100n 2.3 20u 2.3)"))
    extracted = b / "post_layout_extracted.spice"
    text, binding = E._delivered_measurement_deck(project, "blk", extracted, topo["ports"], "blk", topo)
    assert "VMAIN vp vn dc 2.3\n" in text
    assert "pwl(" not in text
    assert binding["power_sources"][0]["dc_plateau"] == "2.3"
    assert binding["power_sources"][0]["source_value"] == "pwl(0 0 100n 2.3 20u 2.3)"
    assert binding["power_sources"][0]["dc_selection"] == "pwl_terminal_plateau"
    assert ".options gminsteps=0\n" in text
    assert binding["native_op_solver"]["gminsteps"] == 0
    assert ".options reltol=1e-05\n" in text and "\nop\n" in text
    assert "tran 1n 1u" not in text


def test_native_op_explicit_dc_takes_precedence_over_poweron_waveform(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb = b / "tb_blk.sp"
    tb.write_text(tb.read_text().replace("VMAIN vp vn 2.3", "VMAIN vp vn dc 2.1 pwl(0 0 100n 2.3 20u 2.3)"))
    extracted = b / "post_layout_extracted.spice"
    before = extracted.read_bytes()
    text, binding = E._delivered_measurement_deck(project, "blk", extracted, topo["ports"], "blk", topo)
    assert "VMAIN vp vn dc 2.1\n" in text and "pwl(" not in text
    assert binding["power_sources"][0]["dc_selection"] == "explicit_dc"
    assert "gminsteps" not in text
    assert binding["power_sources"][0]["dc_plateau"] == "2.1"
    assert extracted.read_bytes() == before
    assert "RLOAD out vn 7k" in text


@pytest.mark.parametrize("supply", [
    "pwl(0 0 100n 2.3 20u 2.3)",
    "dc 2.1 pwl(0 0 100n 2.3 20u 2.3)",
])
def test_transient_deck_preserves_delivered_poweron_sources(tmp_path, monkeypatch, supply):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb = b / "tb_blk.sp"
    tb.write_text(tb.read_text().replace("VMAIN vp vn 2.3", f"VMAIN vp vn {supply}"))
    text, _ = E._delivered_measurement_deck(
        project, "blk", b / "post_layout_extracted.spice", topo["ports"], "blk", topo,
        operating_point=False)
    assert f"VMAIN vp vn {supply}\n" in text
    assert "gminsteps" not in text
    assert "VREF control vn 0.4\n" in text
    assert "VZERO vn 0 0\n" in text
    assert "RLOAD out vn 7k\n" in text


@pytest.mark.parametrize("setting", ["GMINSTEPS = 12", "srcsteps=0", "itl6=0", "noopiter",
                                     "gminfactor=5", "method=gear\n+ gminsteps=8"])
def test_plateau_op_keeps_delivered_convergence_options(tmp_path, monkeypatch, setting):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb = b / "tb_blk.sp"
    tb.write_text(tb.read_text().replace(
        "VMAIN vp vn 2.3", f"VMAIN vp vn pwl(0 0 100n 2.3 20u 2.3)\n.option {setting}"))
    text, binding = E._delivered_measurement_deck(
        project, "blk", b / "post_layout_extracted.spice", topo["ports"], "blk", topo)
    assert ".option " + setting.replace("\n+ ", " ") + "\n" in text
    assert ".options gminsteps=0" not in text and "gminsteps" not in binding["native_op_solver"]


@pytest.mark.parametrize("location", ["stimulus", "model", "extraction"])
def test_plateau_op_respects_included_stepping(tmp_path, monkeypatch, location):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb, extracted = b / "tb_blk.sp", b / "post_layout_extracted.spice"
    tb.write_text(tb.read_text().replace("2.3", "pwl(0 0 100n 2.3 20u 2.3)"))
    (b / "bias.inc").write_text(".options gminsteps=12 srcsteps=0\n")
    path = {"stimulus": tb, "model": b / "device.lib", "extraction": extracted}[location]
    content = path.read_text()
    first = {"stimulus": "VMAIN", "model": "* source-owned", "extraction": ".subckt"}[location]
    path.write_text(content.replace(first, '.include "bias.inc"\n' + first))
    text, binding = E._delivered_measurement_deck(project, "blk", extracted, topo["ports"], "blk", topo)
    assert "VMAIN vp vn dc 2.3\n" in text
    assert "gminsteps=0" not in text and "gminsteps" not in binding["native_op_solver"]


@pytest.mark.parametrize("feed", [
    "Vdc bus vn 2.3\nRline bus vp 0.01\nVoff vp control pwl(0 0 100n 0.1 20u 0.1)",
    "VMAIN vp vn pwl(0 0 100n 2.3 20u 2.3)\nVaux vp other 0.5",
    "VMAIN vp vn pwl(0 0 100n 2.3 20u 2.3)\n.include aux.inc",
])
def test_plateau_op_requires_one_direct_rail_pair(tmp_path, monkeypatch, feed):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    tb = b / "tb_blk.sp"
    (b / "aux.inc").write_text("Vaux vp other 0.5\n")
    tb.write_text(tb.read_text().replace("VMAIN vp vn 2.3", feed).replace("VREF control vn 0.4\n", ""))
    text, binding = E._delivered_measurement_deck(
        project, "blk", b / "post_layout_extracted.spice", topo["ports"], "blk", topo)
    assert "gminsteps" not in text and "gminsteps" not in binding["native_op_solver"]


@pytest.mark.parametrize("source,expected", [
    ("", 1e-5), (".options reltol=1e-3", 1e-5),
    (".option reltol=1e-7", 1e-7), (".options reltol=2u", 2e-6),
])
def test_native_op_precision_never_loosens_source_reltol(source, expected):
    cards, binding = E._native_op_precision([source])
    assert cards == [f".options reltol={expected:.12g}"]
    assert binding["reltol"] == expected
    assert binding["residual_acceptance"] == "unchanged_native_check"


def test_native_op_source_precision_expression_is_not_overwritten():
    cards, binding = E._native_op_precision([".param tol=1e-8", ".options reltol={tol}"])
    assert cards == []
    assert binding["source_reltol"] == ["{tol}"]
    assert binding["selection"] == "source_expression_preserved"


def test_native_op_solver_defaults_gear_and_preserves_an_explicit_method():
    cards, binding = E._native_op_solver([])
    assert cards == [".options method=gear"]
    assert binding["method"] == "gear" and binding["num_threads"] == 1
    assert binding["omp_wait_policy"] == "PASSIVE" and binding["gomp_spincount"] == 0
    cards, binding = E._native_op_solver([".options method=trap trtol=1"])
    assert cards == [] and binding["method"] == "trap"
    assert binding["selection"] == "delivered_source"


def test_selected_native_binary_is_bound_and_scheduled(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(E, "_docker_exec_raw", lambda *a, **k: (0, "", ""))
    native = E._docker_exec
    commands = []
    def capture(*args, **kwargs):
        commands.append(args[1])
        return native(*args, **kwargs)
    monkeypatch.setattr(E, "_docker_exec", capture)
    rec, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo,
                                             ngspice_bin="/candidate/ngspice")
    assert rec is not None, why
    assert rec["native_binary"] == {"path": "/candidate/ngspice", "selection": "explicit"}
    assert "OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0 /candidate/ngspice -b" in commands[-1]
    assert ".options method=gear" in (b / "a8_native_measurement.sp").read_text()
    assert "set num_threads=1" in (b / "a8_native_measurement.sp").read_text()











@pytest.mark.parametrize("native_rc,native_text", [(1, "MACRO failed\n"), (0, "")])
def test_native_lef_failure_preserves_prior_delivery(tmp_path, monkeypatch, native_rc, native_text):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    _select_fixture_binary(monkeypatch)
    h = project / "phase3/analog/hardmacro/blk"
    h.mkdir(parents=True)
    delivered = h / "blk.lef"
    delivered.write_text("prior native delivery\n")
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/native.magicrc")
    def native(container, cmd, timeout=900, *, marker=None, log_path=None):
        output = Path(re.search(r"(?m)^lef write (.+) -hide$", (h / marker).read_text()).group(1))
        assert output != delivered and output.is_file() and output.read_bytes() == b""
        output.write_text(native_text)
        return native_rc, "", "native failure"
    monkeypatch.setattr(E, "_docker_exec", native)
    result = E.emit_block(project, "blk", "container", "/pdk")
    assert result["emitted"] is False and result["rc"] == 2
    assert delivered.read_text() == "prior native delivery\n"
    assert not list(h.glob(".blk-native-lef-*"))


@pytest.mark.parametrize("roles,value,accepted", [
    (["cap"], 0.0, True),
    (["res"], 0.0, True),
    (["cap", "res"], 0.0, True),
    (["cap", "nmos"], 0.0, False),
    (["pmos"], 0.0, False),
    (["bjt"], 0.0, False),
    ([], 0.0, False),
    (["unknown"], 0.0, False),
    (["nmos"], 0.5, True),
    (["cap"], False, False),
    (["cap"], -0.5, False),
    (["cap"], float("nan"), False),
    (["cap"], float("inf"), False),
])
def test_characterized_leakage_follows_declared_device_inventory(
        tmp_path, roles, value, accepted):
    project, b, topo = _write_native_measurement_fixture(tmp_path, value=value)
    topo["devices"] = [{"name": f"device_{i}", "role": role}
                       for i, role in enumerate(roles)]
    (b / "topology.json").write_text(json.dumps(topo))
    log = b / "a8_native_measurement.ngspice.log"
    power_w = value if isinstance(value, bool) else value * 1e-3
    log.write_text(f"ngspice-47\npwr = {power_w}\n")
    path = b / E._A8_MEASUREMENT
    rec = json.loads(path.read_text())
    path.write_text(json.dumps(rec))
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert (got is not None) is accepted, why
    if accepted:
        assert got["liberty_value"] == pytest.approx(value * 1000)


def test_passive_inventory_still_requires_characterized_leakage(tmp_path):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    topo["devices"] = [{"name": "storage", "role": "cap"}]
    (b / "a8_native_measurement.ngspice.log").write_text("native OP completed without terminal power\n")
    got, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is None and "no ngspice terminal-power result" in why


@pytest.mark.parametrize("native_power", [1e-30, 0.0005])
def test_passive_inventory_uses_its_nonzero_native_dc_power(tmp_path, native_power):
    project, b, topo = _write_native_measurement_fixture(tmp_path, value=0.0)
    topo["devices"] = [{"name": "storage", "role": "cap"}]
    (b / "topology.json").write_text(json.dumps(topo))
    log = b / "a8_native_measurement.ngspice.log"
    log.write_text(f"ngspice-47\npwr = {native_power}\n")
    path = b / E._A8_MEASUREMENT
    rec = json.loads(path.read_text())
    path.write_text(json.dumps(rec))
    got, _why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
    assert got is not None, _why
    assert got["value"] == pytest.approx(native_power, rel=1e-12, abs=0)


@pytest.mark.parametrize("roles,accepted", [(["cap", "res"], True), (["nmos"], False)])
def test_native_dc_zero_uses_the_same_inventory_rule(tmp_path, monkeypatch, roles, accepted):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    topo["devices"] = [{"name": f"device_{i}", "role": role}
                       for i, role in enumerate(roles)]
    (b / "topology.json").write_text(json.dumps(topo))
    native = E._docker_exec

    def zero_power(*args, marker=None, **kwargs):
        result = native(*args, marker=marker, **kwargs)
        if marker == "a8_native_measurement.sp":
            (b / "a8_native_ngspice.log").write_text("idd = 0\npwr = 0\n")
        return result

    monkeypatch.setattr(E, "_docker_exec", zero_power)
    rec, why = E._native_measurement_produce(
        project, "blk", "", "/pdk", b / "blk.gds", topo)
    assert (rec is not None) is accepted, why
    if accepted:
        loaded, why = E.load_native_measurement(project, "blk", b / "blk.gds", topo)
        assert loaded is not None, why
        assert loaded["value"] == 0.0


def _moved_model_fixture(tmp_path, monkeypatch):
    from _hostpaths import require_repo
    registry = json.loads(require_repo(
        'vibe-ic-marketplace/plugins/vibe-ic/programs/pdk_registry.json').read_text())
    family = next(row['name'] for row in registry['pdks'] if row['name'] != 'custom_auto_detect')
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    root = tmp_path / 'image-pdk' / family
    records, lines, assets = [], [], []
    for index, directive in enumerate(('.lib', '.include', '.inc')):
        suffix = Path('libs.tech/ngspice/models') / f'neutral{index}.lib'
        original = tmp_path / 'old-carrier' / family / suffix
        runtime = root / suffix
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.write_text('* identical recorded model content\n')
        section = 'nom' if directive == '.lib' else None
        lines.append(f'{directive} {original}' + (' nom' if section else ''))
        records.append({'path': str(original), 'section': section})
        assets.append(runtime)
    (b / E._A8_MEASUREMENT).write_text(json.dumps({'model_bindings': records}))
    (b / 'blk.sp').write_text('\n'.join(lines) + '\n.subckt blk vp vn control out\nR1 vp out 11k\n.ends blk\n')
    monkeypatch.setenv('PDK_ROOT', str(root))
    return project, b, topo, root, records, assets


def test_native_models_same_content_moved_path_is_consumed_and_reloadable(tmp_path, monkeypatch):
    project, b, topo, root, original, assets = _moved_model_fixture(tmp_path, monkeypatch)
    before = (b / 'blk.sp').read_bytes()
    rec, why = E._native_measurement_produce(project, 'blk', '', str(root), b / 'blk.gds', topo)
    assert why == ''
    assert rec is not None, why
    deck = (b / 'a8_native_measurement.sp').read_text()
    assert all(str(asset) in deck for asset in assets)
    assert all(row['path'] not in deck for row in original)
    assert [row['path'] for row in rec['model_bindings']] == [row['path'] for row in original]
    assert [row['resolved_path'] for row in rec['model_bindings']] == list(map(str, assets))
    loaded, why = E.load_native_measurement(project, 'blk', b / 'blk.gds', topo)
    assert loaded is not None, why
    assert (b / 'blk.sp').read_bytes() == before
    assert all(not Path(row['path']).exists() for row in original)


@pytest.mark.parametrize('damage', ['two_candidates', 'missing'])
def test_native_models_unproven_rebind_refuses_before_op(tmp_path, monkeypatch, damage):
    project, b, topo, root, original, assets = _moved_model_fixture(tmp_path, monkeypatch)
    if damage == 'changed':
        assets[0].write_text('* a different model\n')
    elif damage == 'two_candidates':
        second = root / root.name / assets[0].relative_to(root)
        second.parent.mkdir(parents=True)
        second.write_bytes(assets[0].read_bytes())
    elif damage == 'missing':
        assets[0].unlink()
    else:
        original[0]['sha256'] = None
        (b / E._A8_MEASUREMENT).write_text(json.dumps({'model_bindings': original}))
    before = (b / E._A8_MEASUREMENT).read_bytes()
    attempts = []
    rec, why = E._native_measurement_produce(project, 'blk', '', str(root), b / 'blk.gds', topo,
                                             native_attempts=attempts)
    assert rec is None
    assert 'A8_MODEL_ASSET_UNRESOLVED' in why
    assert not any(row['tool'] == 'ngspice' for row in attempts)
    assert (b / E._A8_MEASUREMENT).read_bytes() == before




def _malformed_model_receipt(rec, damage):
    rec = json.loads(json.dumps(rec))
    values = {'null': None, 'array': [], 'object': {}, 'string': 'invalid',
              'number': 17, 'bool': False, 'empty': '', 'invalid': 'not-a-sha256'}
    if damage == 'invalid_json':
        return '{'
    if damage == 'invalid_utf8':
        return b'\xff'
    if damage == 'oversized_number':
        return '9' * 5000
    if damage.startswith('top_'):
        rec = values[damage.removeprefix('top_')]
    elif damage == 'missing_bindings':
        del rec['model_bindings']
    elif damage.startswith('bindings_'):
        rec['model_bindings'] = ([] if damage == 'bindings_empty' else
                                 values[damage.removeprefix('bindings_')])
    elif damage.startswith('row_'):
        rec['model_bindings'][0] = ({} if damage == 'row_empty' else
                                    values[damage.removeprefix('row_')])
    elif damage.startswith('missing_'):
        del rec['model_bindings'][0][damage.removeprefix('missing_')]
    else:
        field, kind = damage.rsplit('_', 1)
        rec['model_bindings'][0][field] = values[kind]
    return json.dumps(rec)


@pytest.mark.parametrize('damage', ('invalid_json', 'invalid_utf8', 'oversized_number', 'top_null', 'top_array', 'top_string', 'top_number', 'top_bool'))
def test_native_measurement_consumer_refuses_malformed_json(tmp_path, monkeypatch, damage):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    rec, why = E._native_measurement_produce(project, 'blk', '', '/pdk', b / 'blk.gds', topo)
    assert rec is not None, why
    path = b / E._A8_MEASUREMENT
    payload = _malformed_model_receipt(rec, damage)
    path.write_bytes(payload if isinstance(payload, bytes) else payload.encode())
    before = path.read_bytes()
    loaded, why = E.load_native_measurement(project, 'blk', b / 'blk.gds', topo)
    assert loaded is None
    assert path.read_bytes() == before


@pytest.mark.parametrize('damage', ['invalid_json', 'invalid_utf8', 'oversized_number', 'top_null', 'top_array', 'top_string', 'top_number', 'top_bool', 'missing_bindings', 'bindings_null', 'bindings_object', 'bindings_string', 'bindings_number', 'bindings_bool', 'bindings_empty', 'row_null', 'row_array', 'row_string', 'row_number', 'row_bool', 'row_empty', 'missing_path', 'path_null', 'path_array', 'path_object', 'path_number', 'path_empty', 'missing_section', 'section_array', 'section_object', 'section_number', 'section_empty', 'resolved_path_null', 'resolved_path_array', 'resolved_path_object', 'resolved_path_number', 'resolved_path_empty'])
def test_native_model_rows_reject_malformed_paths_and_sections(tmp_path, monkeypatch, damage):
    project, b, topo, root, records, assets = _moved_model_fixture(tmp_path, monkeypatch)
    payload = _malformed_model_receipt({'model_bindings': records}, damage)
    try:
        document = json.loads(payload)
    except (ValueError, UnicodeError):
        document = None
    rows = document.get('model_bindings') if isinstance(document, dict) else None
    with pytest.raises(ValueError, match='A8_MODEL_ASSET_UNRESOLVED'):
        E._validated_model_bindings(rows)
@pytest.fixture
def runtime_magicrc_case(tmp_path, monkeypatch):
    project, b, topo = _write_native_measurement_fixture(tmp_path)
    _select_fixture_binary(monkeypatch)
    root = tmp_path / "runtime pdks"
    tech = E.layout_tech(b)
    rcfile = root / tech / "libs.tech/magic" / f"{tech}.magicrc"
    rcfile.parent.mkdir(parents=True)
    rcfile.write_text("# runtime technology\n")
    other = root / "another-tech/libs.tech/magic/another-tech.magicrc"
    other.parent.mkdir(parents=True)
    other.write_text("# different technology\n")
    monkeypatch.setenv("PDK_ROOT", str(root))
    execute = E._docker_exec
    exports = []

    def run(container, cmd, timeout=900, *, marker=None, log_path=None):
        if marker is None:
            if container:
                assert container == "selected-runtime"
                if "${PDK_ROOT:-}" in cmd:
                    return 0, str(root), ""
            return execute("", cmd, timeout)
        exports.append(cmd)
        hdir = project / "phase3/analog/hardmacro/blk"
        output = Path(re.search(r"(?m)^lef write (.+) -hide$",
                                (hdir / marker).read_text()).group(1))
        output.write_text("MACRO blk\n" + "".join(
            f"  PIN {port}\n    PORT\n      LAYER metal1 ;\n"
            f"        RECT 0 0 1 1 ;\n    END\n  END {port}\n"
            for port in topo["ports"]) + "END blk\n")
        return 0, "", ""

    monkeypatch.setattr(E, "_docker_exec", run)
    return project, root, rcfile, exports


@pytest.mark.parametrize("container", ["", "selected-runtime"])
@pytest.mark.parametrize("missing", [False, True], ids=["present", "missing"])
def test_cli_uses_runtime_pdk_root_with_existing_magicrc_resolver(
        runtime_magicrc_case, monkeypatch, container, missing, capsys):
    project, root, rcfile, exports = runtime_magicrc_case
    if container:
        monkeypatch.setenv("PDK_ROOT", "/unrelated-host-pdk")
    if missing:
        rcfile.unlink()
    report = project / "a8.json"
    rc = E.main([str(project), "--block", "blk", "--container", container,
                 "--json", str(report)])
    result = json.loads(report.read_text())["blocks"][0]
    if missing:
        assert rc == 2 and result["emitted"] is False
        assert result["reason"] == (
            f"no magicrc under {root} for the technology the layout declares "
            f"({rcfile.stem}); expected {rcfile}")
        assert "A8_EMIT blk: REFUSED" in capsys.readouterr().out
        assert exports == []
    else:
        assert rc == 0 and result["emitted"] is True, result
        assert result["magicrc"] == str(rcfile)
        assert len(exports) == 1 and str(rcfile) in exports[0]


def test_cli_explicit_pdk_root_overrides_runtime_declaration(
        runtime_magicrc_case, monkeypatch):
    project, root, rcfile, exports = runtime_magicrc_case
    monkeypatch.setenv("PDK_ROOT", "/unrelated-runtime-pdk")
    report = project / "a8.json"
    assert E.main([str(project), "--block", "blk", "--container", "",
                   "--pdk-root", str(root), "--json", str(report)]) == 0
    result = json.loads(report.read_text())["blocks"][0]
    assert result["magicrc"] == str(rcfile) and len(exports) == 1


def test_cli_without_declared_pdk_root_refuses_before_export(
        runtime_magicrc_case, monkeypatch, capsys):
    project, _root, _rcfile, exports = runtime_magicrc_case
    monkeypatch.delenv("PDK_ROOT")
    report = project / "a8.json"
    assert E.main([str(project), "--block", "blk", "--container", "",
                   "--json", str(report)]) == 2
    result = json.loads(report.read_text())["blocks"][0]
    assert result["emitted"] is False
    assert result["reason"] == "selected runtime declares no PDK_ROOT"
    assert "A8_EMIT blk: REFUSED" in capsys.readouterr().out
    assert exports == []


@pytest.mark.parametrize("cached", [True, False], ids=["cached", "uncached"])
@pytest.mark.parametrize("foreign", ["root_startup", "sibling_variant", "sibling_same_filename"])
def test_cli_refuses_other_variant_and_names_expected_path(
        runtime_magicrc_case, foreign, cached):
    project, root, rcfile, exports = runtime_magicrc_case
    rcfile.unlink()
    if foreign == "root_startup":
        other = root / "libs.tech/magic/foreign.magicrc"
    elif foreign == "sibling_variant":
        other = root / "foreign/libs.tech/magic/foreign.magicrc"
    else:
        other = root / "foreign/libs.tech/magic" / rcfile.name
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("# a different variant\n")
    if not cached:
        (project / "phase3/analog/blk" / E._A8_MEASUREMENT).unlink()
    report = project / "refused.json"
    rc = E.main([str(project), "--block", "blk", "--container", "",
                 "--json", str(report)])
    result = json.loads(report.read_text())["blocks"][0]
    assert rc == 2 and result["emitted"] is False, result
    assert str(rcfile) in result["reason"]
    assert exports == []


@pytest.mark.parametrize("exact", [False, True], ids=["ambiguous", "exact_declared"])
def test_cli_never_resolves_magicrc_ambiguity_by_order(runtime_magicrc_case, exact):
    project, _root, rcfile, exports = runtime_magicrc_case
    alternatives = [rcfile.with_name(name) for name in ("aaa.magicrc", "zzz.magicrc")]
    for path in alternatives:
        path.write_text("# another startup candidate\n")
    if not exact:
        rcfile.unlink()
    report = project / "ambiguity.json"
    rc = E.main([str(project), "--block", "blk", "--container", "",
                 "--json", str(report)])
    result = json.loads(report.read_text())["blocks"][0]
    if exact:
        assert rc == 0 and result["emitted"] is True, result
        assert result["magicrc"] == str(rcfile)
        assert len(exports) == 1 and str(rcfile) in exports[0]
    else:
        assert rc == 2 and result["emitted"] is False, result
        assert "ambiguous" in result["reason"]
        assert str(rcfile) in result["reason"]
        assert all(str(path) in result["reason"] for path in alternatives)
        assert exports == []


@pytest.mark.parametrize("entry", ["directory", "dangling_link"])
def test_cli_requires_the_exact_magicrc_to_be_a_file(runtime_magicrc_case, entry):
    project, _root, rcfile, exports = runtime_magicrc_case
    rcfile.unlink()
    if entry == "directory":
        rcfile.mkdir()
    else:
        rcfile.symlink_to(rcfile.with_name("absent-target"))
    report = project / "missing-file.json"
    rc = E.main([str(project), "--block", "blk", "--container", "",
                 "--json", str(report)])
    result = json.loads(report.read_text())["blocks"][0]
    assert rc == 2 and result["emitted"] is False, result
    assert str(rcfile) in result["reason"]
    assert exports == []


def test_leakage_unit_is_a_library_attribute():
    text = E.interface_liberty("blk", ["vp", "vn"], ["control", "out"], {
        "liberty_value": 52.9, "liberty_power_unit": "1uW"})
    assert 'leakage_power_unit : "1uW";' in text.split('cell (blk)', 1)[0]
    assert 'cell_leakage_power : 52.9;' in text.split('cell (blk)', 1)[1]


@pytest.mark.parametrize("output", ["out", "result_p"])
def test_no_load_power_excludes_arbitrary_external_loads(tmp_path, monkeypatch, output):
    binary = shutil.which("ngspice")
    if binary is None:
        pytest.skip("native ngspice is required for the terminal-power regression")
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    extracted = b / "post_layout_extracted.spice"
    topo["ports"][-1] = output
    (b / "blk.sp").write_text((b / "blk.sp").read_text().replace(" out", " " + output))
    l9 = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    doc = json.loads(l9.read_text())
    doc["instances"][0]["ports"][-1]["name"] = output
    l9.write_text(json.dumps(doc))
    extracted.write_text(f'.subckt blk vp vn control {output}\nRBIAS vp vn 100k\nRDRIVE vp {output} 11k\n.ends blk\n')
    powers = []
    for load_ua in (500, 2500):
        (b / "tb_blk.sp").write_text(
            '.include blk.sp\nVMAIN vp vn 2.3\nVZERO vn 0 -0.4\n'
            f'VREF control vn 0.4\nXDUT vp vn control {output} blk\n'
            f'ILOAD {output} vn {load_ua}u\nIBYPASS vp vn 1m\n'
            f'RLOAD {output} vn 7k\nXLOAD {output} vn external_load\n'
            'V_A8_supply_0 auxiliary vn 0\nRcollision a8_dut_3 vn 1k\n'
            '.subckt external_load p n\nRCHILD p n 3k\n.ends external_load\n.end\n')
        text, _ = E._delivered_measurement_deck(project, "blk", extracted, topo["ports"], "blk", topo)
        deck = b / f"no_load_{load_ua}.sp"
        deck.write_text(text)
        result = subprocess.run([binary, '-b', str(deck)], cwd=b,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        value = re.search(r'(?mi)^pwr\s*=\s*(\S+)', result.stdout)
        assert value, result.stdout
        powers.append(float(value[1]))
    assert powers == pytest.approx([52.9e-6, 52.9e-6], rel=1e-6)


def test_no_load_characterization_requires_l9_directions(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    (project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").unlink()
    with pytest.raises(ValueError, match="L9"):
        E._delivered_measurement_deck(project, "blk", b / "post_layout_extracted.spice",
                                      topo["ports"], "blk", topo)


def test_no_load_characterization_rejects_conflicting_l9_instances(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    path = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    doc = json.loads(path.read_text())
    conflict = json.loads(json.dumps(doc["instances"][0]))
    conflict["name"] = "U1"
    conflict["ports"][-1]["direction"] = "input"
    doc["instances"].append(conflict)
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="consistent L9"):
        E._delivered_measurement_deck(project, "blk", b / "post_layout_extracted.spice",
                                      topo["ports"], "blk", topo)


@pytest.mark.parametrize("device, expected", [("C1 TOP VSS 1p", 0), ("R1 TOP VSS 100k", 10e-6)])
def test_no_load_passive_without_power_pin_uses_native_terminal_power(tmp_path, monkeypatch, device, expected):
    binary = shutil.which("ngspice")
    if binary is None:
        pytest.skip("native ngspice is required for the terminal-power regression")
    project, b, _ = _source_power_fixture(tmp_path, monkeypatch)
    topo = {"ports": ["TOP", "VSS"], "rails": {"vss": "VSS"},
            "devices": [{"role": "cap" if device.startswith("C") else "res"}]}
    (b / "blk.sp").write_text('.lib device.lib nom\n.subckt blk TOP VSS\n' + device + '\n.ends blk\n')
    extracted = b / "post_layout_extracted.spice"
    extracted.write_text('.subckt blk TOP VSS\n' + device + '\n.ends blk\n')
    (b / "tb_blk.sp").write_text('.include blk.sp\nVBIAS top_bias 0 1\nXDEVICE top_bias 0 blk\n.end\n')
    (project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").write_text(json.dumps({"instances": [{
        "block_type": "blk", "ports": [
            {"name": "TOP", "type": "analog", "direction": "inout"},
            {"name": "VSS", "type": "ground", "direction": "inout"}]}]}))
    text, _ = E._delivered_measurement_deck(project, "blk", extracted, topo["ports"], "blk", topo)
    deck = b / "passive.sp"
    deck.write_text(text)
    result = subprocess.run([binary, '-b', str(deck)], cwd=b, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    power = re.search(r'(?mi)^pwr\s*=\s*(\S+)', result.stdout)
    assert power, result.stdout
    assert float(power[1]) == pytest.approx(expected, rel=1e-6, abs=1e-18)
    assert 'let idd = 0' not in text


@pytest.mark.parametrize("current", [False, True], ids=["legacy", "current_unloaded"])
def test_production_only_reuses_current_unloaded_measurement(tmp_path, monkeypatch, current):
    if current:
        project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
        measured, why = E._native_measurement_produce(project, "blk", "", "/pdk", b / "blk.gds", topo)
        assert measured is not None, why
    else:
        project, b, _ = _write_native_measurement_fixture(tmp_path)
    monkeypatch.setattr(E, "_selected_native_binary", lambda *a, **k: (
        {"path": "/usr/bin/ngspice", "selection": "discovered"}, ""))
    attempts = []
    monkeypatch.setattr(E, "_native_measurement_produce", lambda *a, **k: (
        attempts.append(a[1]) or (None, "native rerun reached")))
    monkeypatch.setattr(E, "magicrc_for", lambda *a, **k: "/pdk/current.magicrc")
    monkeypatch.setattr(E, "_docker_exec", lambda *a, **k: (1, "", "native LEF export reached"))
    result = E.emit_block(project, "blk", "", "/pdk")
    if current:
        assert attempts == [] and "magic wrote no valid LEF" in result["reason"]
    else:
        assert attempts == ["blk"] and "native rerun reached" in result["reason"]


def test_native_a8_uses_selected_pdk_ngspice_startup(tmp_path, monkeypatch):
    import shlex
    import analog_native_flow
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    startup = tmp_path / 'selected pdk startup'
    calls = []
    monkeypatch.setattr(analog_native_flow, '_local_ngspice_startup',
        lambda root, cwd, image: ({'SPICE_USERINIT_DIR': str(startup), 'PDK': 'neutral'},
                                  {'path': str(startup / '.spiceinit')}))
    execute = E._docker_exec
    def capture(container, command, **kwargs):
        if kwargs.get('marker') == 'a8_native_measurement.sp':
            calls.append(command)
        return execute(container, command, **kwargs)
    monkeypatch.setattr(E, '_docker_exec', capture)
    record, reason = E._native_measurement_produce(project, 'blk', '', '/pdk', b / 'blk.gds', topo)
    assert record is not None, reason
    assert len(calls) == 1
    assert "SPICE_USERINIT_DIR=" + shlex.quote(str(startup)) in calls[0]
    assert "PDK=neutral" in calls[0]


def test_native_a8_missing_pdk_startup_does_not_launch_ngspice(tmp_path, monkeypatch):
    import analog_native_flow
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    def absent(*args):
        raise ValueError('NGSPICE_NATIVE_INIT_MISSING: selected PDK startup')
    monkeypatch.setattr(analog_native_flow, '_local_ngspice_startup', absent)
    execute = E._docker_exec
    calls = []
    def capture(container, command, **kwargs):
        calls.append(kwargs.get('marker'))
        return execute(container, command, **kwargs)
    monkeypatch.setattr(E, '_docker_exec', capture)
    record, reason = E._native_measurement_produce(project, 'blk', '', '/pdk', b / 'blk.gds', topo)
    assert record is None and 'NGSPICE_NATIVE_INIT_MISSING' in reason
    assert 'a8_native_measurement.sp' not in calls


def test_topology_authored_pins_support_unloaded_power_without_l9_instances(tmp_path, monkeypatch):
    binary = shutil.which('ngspice')
    if binary is None:
        pytest.skip('native ngspice required')
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    data = json.loads(l9.read_text())
    topo['interface_pins'] = data['instances'][0]['ports']
    l9.write_text(json.dumps({'submodules': [{'name': 'blk', 'ports': topo['ports']}]}))
    extracted = b / 'post_layout_extracted.spice'
    extracted.write_text('.subckt blk vp vn control out\nRBIAS vp vn 100k\nRDRIVE vp out 11k\n.ends blk\n')
    text, _ = E._delivered_measurement_deck(project, 'blk', extracted, topo['ports'], 'blk', topo)
    deck = b / 'unloaded-topology.sp'
    deck.write_text(text)
    result = subprocess.run([binary, '-b', str(deck)], cwd=b, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    power = re.search(r'(?mi)^pwr\s*=\s*(\S+)', result.stdout)
    assert power and float(power[1]) == pytest.approx(52.9e-6, rel=1e-6)


def test_topology_authored_pins_do_not_override_conflicting_source_direction(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    data = json.loads(l9.read_text())
    topo['interface_pins'] = json.loads(json.dumps(data['instances'][0]['ports']))
    topo['interface_pins'][-1]['direction'] = 'input'
    with pytest.raises(ValueError, match='conflict'):
        E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)


def test_source_input_and_topology_bidirectional_supply_are_compatible(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    pins = json.loads(l9.read_text())['instances'][0]['ports']
    topo['interface_pins'] = json.loads(json.dumps(pins))
    topo['interface_pins'][0]['direction'] = 'inout'
    text, _ = E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)
    assert 'VMAIN vp vn 2.3' in text


def test_topology_pins_do_not_override_malformed_l9(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    topo['interface_pins'] = json.loads(l9.read_text())['instances'][0]['ports']
    l9.write_text('{invalid json')
    with pytest.raises(ValueError, match='L9'):
        E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)


def test_topology_pins_do_not_override_unreadable_l9(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    topo['interface_pins'] = json.loads(l9.read_text())['instances'][0]['ports']
    l9.unlink()
    l9.symlink_to(l9.parent / 'missing-source.json')
    with pytest.raises(ValueError, match='L9'):
        E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)


def test_topology_pins_do_not_override_invalid_l9_instance_row(tmp_path, monkeypatch):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    topo['interface_pins'] = json.loads(l9.read_text())['instances'][0]['ports']
    l9.write_text(json.dumps({'instances': [None]}))
    with pytest.raises(ValueError, match='L9'):
        E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)


@pytest.mark.parametrize('pins', [[], [{'name': 'foreign', 'direction': 'input'}], [{'name': 'foreign'}]])
def test_topology_pins_allow_valid_unrelated_l9_instance(tmp_path, monkeypatch, pins):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    topo['interface_pins'] = json.loads(l9.read_text())['instances'][0]['ports']
    l9.write_text(json.dumps({'instances': [{'block_type': 'other', 'ports': pins}]}))
    text, _ = E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice', topo['ports'], 'blk', topo)
    assert 'VMAIN vp vn 2.3' in text


@pytest.mark.parametrize('instance', [
    {}, {'ports': []}, {'block_type': 'other'},
    {'name': 'U1', 'ports': []},
    {'block_type': 'other', 'master': 7, 'ports': []},
    {'block_type': '', 'ports': []}, {'block_type': 7, 'ports': []},
    {'block_type': 'other', 'ports': None},
    {'block_type': 'other', 'ports': [None]},
    {'block_type': 'other', 'ports': [{}]},
    {'block_type': 'other', 'ports': [{'name': '  '}]},
    {'block_type': 'other', 'ports': [{'name': 'x'}, {'name': 'x'}]},
    {'block_type': 'other', 'ports': [{'name': 'x', 'direction': 'sideways'}]},
    {'block_type': 'other', 'ports': [{'name': 'x', 'type': {}}]},
])
def test_malformed_supplied_instance_cannot_be_treated_as_unrelated(tmp_path, monkeypatch, instance):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    topo['interface_pins'] = json.loads(l9.read_text())['instances'][0]['ports']
    l9.write_text(json.dumps({'instances': [instance]}))
    with pytest.raises(ValueError, match='L9'):
        E._delivered_measurement_deck(project, 'blk', b / 'post_layout_extracted.spice',
                                      topo['ports'], 'blk', topo)


@pytest.mark.parametrize('damage', ['empty_instance', 'null_row', 'invalid_ports',
                                    'matching_conflict', 'null_instances'])
def test_wrapped_l9_refuses_malformed_or_conflicting_instances_before_deck(
        tmp_path, monkeypatch, damage):
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    payload = json.loads(l9.read_text())
    topo['interface_pins'] = json.loads(json.dumps(payload['instances'][0]['ports']))
    if damage == 'matching_conflict':
        payload['instances'][0]['ports'][-1]['direction'] = 'input'
    else:
        payload = {'instances': {
            'empty_instance': [{}], 'null_row': [None],
            'invalid_ports': [{'block_type': 'other', 'ports': [{}]}],
            'null_instances': None,
        }[damage]}
    l9.write_text(json.dumps({'layer': 'L9', 'fields': payload}))
    extracted = b / 'post_layout_extracted.spice'
    extracted.write_text('.subckt blk vp vn control out\nRBIAS vp vn 100k\nRDRIVE vp out 11k\n.ends blk\n')
    with pytest.raises(ValueError, match='L9'):
        E._delivered_measurement_deck(project, 'blk', extracted, topo['ports'], 'blk', topo)
    assert not (b / 'a8_native_measurement.sp').exists()


@pytest.mark.parametrize('matching', [True, False])
def test_wrapped_valid_l9_contract_preserves_native_unloaded_power(tmp_path, monkeypatch, matching):
    binary = shutil.which('ngspice')
    if binary is None:
        pytest.skip('native ngspice required')
    project, b, topo = _source_power_fixture(tmp_path, monkeypatch)
    l9 = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    payload = json.loads(l9.read_text())
    topo['interface_pins'] = json.loads(json.dumps(payload['instances'][0]['ports']))
    if not matching:
        payload = {'instances': [{'block_type': 'other', 'ports': [{'name': 'foreign'}]}]}
    l9.write_text(json.dumps({'layer': 'L9', 'instances': [], 'fields': payload}))
    extracted = b / 'post_layout_extracted.spice'
    extracted.write_text('.subckt blk vp vn control out\nRBIAS vp vn 100k\nRDRIVE vp out 11k\n.ends blk\n')
    text, _ = E._delivered_measurement_deck(project, 'blk', extracted, topo['ports'], 'blk', topo)
    path = b / 'wrapped-valid.sp'
    path.write_text(text)
    result = subprocess.run([binary, '-b', str(path)], cwd=b, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    power = re.search(r'(?mi)^pwr\s*=\s*(\S+)', result.stdout)
    assert power and float(power[1]) == pytest.approx(52.9e-6, rel=1e-6)
