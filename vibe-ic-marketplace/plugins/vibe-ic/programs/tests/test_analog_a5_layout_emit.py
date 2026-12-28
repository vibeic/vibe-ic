"""Unit tests for `analog_a5_layout_emit` — A5's producer.

The program shells out to Magic inside an EDA container. These tests do NOT
need one: `Stage.sh` / `Stage.put_text` / `Stage.get` are the seam, and a fake
stage stands in for the container, replaying PDK text and gencell output that
was CAPTURED from a real PDK. The one thing a fake can never prove — that
Magic really draws these devices — was measured separately, and the numbers
are quoted where they matter.

The contract has five invariants and every one of them has an arm here:

  A (I1)  a legal geometry the emitter has never drawn before is DRAWN. This
          is the arm that matters: an emitter that refuses everything also
          refuses the bug.
  B (I2)  a sub-minimum geometry is refused BY NAME, with the rule and the
          FILE, before any probe — never as an AssertionError tuple.
  C (I3)  the bulk-tap search covers the WHOLE structure on the PDK's grid
          and takes the maximum, not the first hit of a ladder.
  D (I4)  a shortfall is DRAWN and RECORDED as a structured deviation naming
          the adjudicator; it is never a refusal and never a silent pass.
  E (I5)  an unreachable tool or PDK is ENV_UNAVAILABLE with the thing NAMED
          and a non-zero exit, and no layout.mag is written.
"""
from __future__ import annotations

import json
import re
import subprocess
from types import SimpleNamespace
from pathlib import Path

import pytest

import _plugin_tree  # noqa: F401  — puts programs/ on sys.path

import analog_a5_layout_emit as A5E
import analog_a5_pdk_device_limits as A5L


# ── PDK text, captured from a real magic PDK ─────────────────────────────
# Two gencell blocks for one model, so `fet_limits`' min-across-blocks rule is
# exercised: the PDK permits 0.13, and taking the LAST match would refuse a
# legal 0.13 um device.
FET_TCL = """
proc pdkns::xx_lv_nmos_defaults {} {
    return {w 0.35 l 0.13 m 1 nf 1 diffcov 100 \\
\t\ttopc 1 botc 1 poverlap 0 doverlap 1 lmin 0.13 wmin 0.15 \\
\t\tclass mosfet guard 1 glc 1 doports 1}
}
proc pdkns::xx_hv_nmos_defaults {} {
    return {w 0.35 l 0.45 m 1 nf 1 diffcov 100 \\
\t\ttopc 1 botc 1 poverlap 0 doverlap 1 lmin 0.45 wmin 0.15 \\
\t\tclass mosfet guard 1 glc 1 doports 1}
}
"""
RES_TCL = """
proc pdkns::rr_defaults {} {
    return {w 0.50 l 2.00 m 1 nx 1 wmin 0.50 lmin 0.50 class resistor \\
\t\tguard 1 doports 1}
}
"""
DRC_TECH = """
 width  m1  180  "Metal1 width < 0.18um (rule M1.a)"
 spacing m1 m1 180 touching_ok \\
\t"Metal1 spacing < 0.18um (rule M1.b)"
"""

# The technology file's LAYER TABLE — the shape a magic PDK ships, with this
# fake PDK's own type names. It is a required PDK read (`read_pdk`), because
# which conductor plane a drawn type occupies is the PDK's answer and not a
# spelling convention: `pdkcapcontact` below is a contact from a capacitor
# plate to metal3, and nothing in its NAME says so.
MAGIC_TECH = """
tech
 format 33
 pdktech
end

planes
 well,w
 active,a
 metal1,m1
 metal2,m2
 cap1,c1
 metal3,m3
end

types
 well nwell,nw
 active pdiff,pd
 active pdiffc,pdc
 active nsubdiff,nsd
 active nsubdiffcont,nsc,nsubdiffc
 active pdksubcont,pdksc
 active poly,p
 active polycont,pc
 metal1 metal1,m1,met1
 metal1 via1,v1
 -metal1 m1fill
 metal2 metal2,m2,met2
 metal3 metal3,m3,met3
 cap1 pdkcap,pcap
 cap1 pdkcapcontact,pdkcapc,pdkcc
end

contact
 nsc      nsubdiff   metal1
 pdc      pdiff      metal1
 pdksc    nsubdiff   metal1
 pc       poly       metal1
 via1     metal1     metal2
 pdkcc    pdkcap     metal3
 stackable
end
"""

# One gencell child, exactly the shape Magic writes: `magscale 1 2` so the
# rectangles are internal units, `rlabel` coordinates internal regardless,
# a four-bar guard ring on a contact type, and four ports.
CHILD_MAG = """magic
tech pdktech
magscale 1 2
timestamp 1
<< nsubdiffcont >>
rect -128 202 128 234
rect -206 -156 -174 156
rect 174 -156 206 156
rect -128 -234 128 -202
<< pdiffc >>
rect -100 -60 -76 60
rect 76 -60 100 60
<< polycont >>
rect -20 128 20 160
<< labels >>
rlabel nsubdiffcont 0 -218 0 -218 0 B
port 1 nsew
rlabel pdiffc -88 0 -88 0 0 D
port 2 nsew
rlabel pdiffc 88 0 88 0 0 S
port 3 nsew
rlabel polycont 0 144 0 144 0 G
port 4 nsew
<< properties >>
string FIXED_BBOX -190 -218 190 218
<< end >>
"""

# A device whose guard ring is genuinely too tight for the tap clearance
# floor: every position on the ring is level with a terminal contact. This is
# the geometry arm D needs, and it is a SEPARATE fixture rather than a lowered
# floor, because lowering the floor to produce a deviation would prove
# nothing about the floor.
TIGHT_CHILD = """magic
tech pdktech
magscale 1 2
timestamp 1
<< pdksubcont >>
rect -106 -60 -90 0
rect -106 0 -90 60
rect 90 -60 106 60
<< pdiffc >>
rect -52 -30 -28 30
rect 28 -30 52 30
<< polycont >>
rect -8 32 8 48
<< labels >>
rlabel pdksubcont 0 -68 0 -68 0 B
port 1 nsew
rlabel pdiffc -40 0 -40 0 0 D
port 2 nsew
rlabel pdiffc 40 0 40 0 0 S
port 3 nsew
rlabel polycont 0 40 0 40 0 G
port 4 nsew
<< properties >>
string FIXED_BBOX -106 -60 106 60
<< end >>
"""

PROBE_MAG = """magic
tech pdktech
magscale 1 2
timestamp 1
<< checkpaint >>
rect 0 0 1 1
use childcell  p0
timestamp 1
transform 1 0 190 0 1 218
box -190 -218 190 218
<< end >>
"""

SCALE_LINE = "A5SCALE 200000 1 2\n"


def _mag_from_script(script: str) -> str:
    """The `.mag` Magic would have written for this layout script.

    A fake cannot draw, but it CAN reflect faithfully: every `magic::gencell`
    becomes the cell instance Magic creates for it, and every `box`+`paint`
    pair becomes the rectangle it paints. That is enough for the A5 gate,
    which is a text parse over exactly those two things."""
    out = ["magic", "tech pdktech", "timestamp 1", "<< checkpaint >>"]
    pending = None
    for line in script.splitlines():
        tok = line.split()
        if not tok:
            continue
        if tok[0] == "box" and len(tok) == 5:
            pending = tok[1:]
        elif tok[0] == "paint" and pending:
            out.append("rect " + " ".join(pending))
        elif line.startswith("magic::gencell"):
            out += [f"use childcell  {tok[2]}", "timestamp 1",
                    "transform 1 0 0 0 1 0", "box 0 0 1 1"]
    out.append("<< end >>")
    return "\n".join(out) + "\n"


def test_internal_rail_anchors_are_not_top_level_labels():
    """Only declared pins may become Magic extraction interface metadata.

    The routing plan records rail anchors in ``plan.ports`` for geometry
    bookkeeping.  Magic promotes a top-cell label to an extracted subckt
    port, so emitting an undeclared anchor widens the A3 interface.  This
    checks only the metadata boundary; the native extraction still decides
    whether a physical open remains.  The declared-pin path remains covered
    by the pin tests below.
    """
    plan = A5E.Plan()
    plan.ports = [("nbias", 10, 20)]
    plan.port_nets = ["vdd", "vss", "vref", "vout"]
    script = A5E.layout_tcl("blk", plan, "/stage")
    assert "label nbias " not in script
    assert "port make" not in script


def test_body_tap_contact_is_derived_from_tech_residues():
    """The body tap must use the PDK's local-to-metal1 contact.

    The Sky130 body label is on a device-contact layer, not on metal1.  A
    guessed via stack leaves the extracted B terminals on ``d9/B``; this
    control requires the producer to derive the bridge from the technology
    contact table and to refuse the answer when that bridge is absent.
    """
    class Layers:
        connects = {
            "viali": ("locali", "metal1"),
            "via1": ("metal1", "metal2"),
        }
        plane_of = {"locali": "locali", "metal1": "metal1",
                    "metal2": "metal2"}
        canon = {"li": "locali", "m1": "metal1"}
        contact_heads = [("mcon", ("li", "m1"))]

    class NoBridge:
        connects = {"via1": ("metal1", "metal2")}
        plane_of = Layers.plane_of

    assert A5E.body_tap_contact_layer(Layers()) == "viali"
    assert A5E.body_tap_metal_contact_layer(Layers()) == "mcon"
    assert A5E.body_tap_local_layer(Layers()) == "locali"
    assert A5E.body_tap_contact_layer(NoBridge()) is None
    assert A5E.body_tap_metal_contact_layer(NoBridge()) is None
    assert A5E.body_tap_local_layer(NoBridge()) is None


def test_direct_m1_body_tap_uses_declared_ring_residue(tmp_path, monkeypatch):
    """A gencell contact that already reaches Metal1 needs no bridge tile.

    The fixture's ``nsc nsubdiff metal1`` declaration is the authority: the
    ring contact itself carries the body to M1.  The producer must therefore
    suppress the locali-to-M1 shortfall without naming that contact or
    inventing a PDK-specific alias.  A missing M1 residue remains a real
    shortfall (the negative assertion below).
    """
    layers = A5L.layer_identity(MAGIC_TECH, "MAGIC_TECH fixture")
    cell = A5E.parse_cell(CHILD_MAG, layers)
    ring = A5E.ring_layer_of(cell)
    assert ring == "nsubdiffcont"
    assert A5E.body_tap_direct_m1_layer(layers, ring) == ring

    class MissingM1:
        canon = {"ring": "ring", "active": "active", "locali": "locali"}
        connects = {"ring": ("active", "locali")}
        plane_of = {"ring": "active", "active": "active",
                    "locali": "locali"}

    assert A5E.body_tap_direct_m1_layer(MissingM1(), "ring") is None

    project = _project(
        tmp_path,
        ".subckt blk d g s b\nxm1 d g s b xx_lv_nmos w=1u l=0.5u\n.ends\n",
    )
    rc, doc = _run(monkeypatch, project, FakeStage())
    rep = doc["blocks"]["blk"]
    assert rc == A5E.RC_OK, doc
    assert rep["result"] == "OK", rep
    assert rep["bulk_tap"]["examined"] == 1
    assert not [d for d in rep["deviations"]
                if d["quantity"] == "body_tap_contact_layer"]


class FakeStage:
    """Stands in for the container, and records what was asked of it."""

    def __init__(self, *, magic=True, pdk=True, drc=True, tech=True,
                 open_ok=True, layout=True, child=None):
        self._child = child or CHILD_MAG
        self.path = "/stage"
        self.host_tmp = None
        self._magic, self._pdk, self._drc = magic, pdk, drc
        self._tech = tech
        self._open_ok, self._layout = open_ok, layout
        self.scripts: dict = {}
        self.commands: list = []

    def open(self):
        return (True, "") if self._open_ok else (False, "no container here")

    def put_text(self, text, name):
        self.scripts[name] = text
        return True, ""

    def get(self, name, dst):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        if name == "a5probe.mag":
            Path(dst).write_text(PROBE_MAG)
            return True, ""
        if name.endswith(".mag") and name != "layout.mag":
            Path(dst).write_text(self._child)
            return True, ""
        if name == "layout.mag":
            if not self._layout:
                return False, "no such file"
            Path(dst).write_text(_mag_from_script(
                self.scripts.get("__layout__", "")))
            return True, ""
        if name.endswith(".gds"):
            Path(dst).write_bytes(b"\x00\x06\x00\x02\x00\x258")
            return True, ""
        return False, "no such file"

    def sh(self, cmd, timeout=900):
        self.commands.append(cmd)
        if cmd.startswith("cd ") and "ls -1 *.mag" in cmd:
            return 0, "childcell.mag\nlayout.mag\n", ""
        if cmd.startswith("command -v magic"):
            return (0, "/bin/magic\n", "") if self._magic else (1, "", "")
        if cmd.startswith("cat "):
            path = cmd.split(None, 1)[1].strip("'\"")
            if path.endswith("-fet.tcl"):
                return (0, FET_TCL, "") if self._pdk else (1, "", "cat: no")
            if path.endswith("-drc.tech"):
                return (0, DRC_TECH, "") if self._drc else (1, "", "cat: no")
            if path.endswith(".tech"):
                return (0, MAGIC_TECH, "") if self._tech else (1, "", "cat: no")
            if path.endswith("-res.tcl"):
                return 0, RES_TCL, ""
            return 1, "", "cat: no such file"
        if cmd.startswith("ls "):
            return 0, "/pdk/x-fet.tcl /pdk/x-res.tcl\n", ""
        if "magic -dnull" in cmd:
            tag = re.search(r"(\S+)\.tcl$", cmd)
            name = tag.group(1) if tag else ""
            if name == "a5probe":
                return 0, SCALE_LINE + "A5_PROBE_OK\n", ""
            self.scripts["__layout__"] = self.scripts.get(f"{name}.tcl", "")
            return 0, "A5_LAYOUT_OK\n", ""
        return 0, "", ""

    def close(self):
        pass


class CielSky130Stage(FakeStage):
    """A Ciel sky130A tree: consolidated Tcl/tech filenames only."""

    TECH_LEF = """VERSION 5.8 ;
LAYER met1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.48 ;
  WIDTH 0.14 ;
  DCCURRENTDENSITY AVERAGE 1 ;
END met1
LAYER via1
  TYPE CUT ;
END via1
LAYER met2
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 0.48 ;
  WIDTH 0.14 ;
  DCCURRENTDENSITY AVERAGE 1 ;
END met2
"""
    CIEL_TECH = (
        DRC_TECH + MAGIC_TECH
    )

    def sh(self, cmd, timeout=900):
        if cmd.startswith("cat "):
            path = cmd.split(None, 1)[1].strip("'\"")
            if path.endswith("sky130A-fet.tcl") or \
                    path.endswith("sky130A-drc.tech"):
                return 1, "", "cat: no such file"
            if path.endswith("/sky130A.tcl"):
                return 0, FET_TCL + RES_TCL, ""
            if path.endswith("/sky130A.tech"):
                return 0, self.CIEL_TECH, ""
            if path.endswith("sky130_fd_sc_hd__nom.tlef"):
                return 0, self.TECH_LEF, ""
        if cmd.startswith("ls "):
            if "techlef" in cmd:
                return 0, "/pdk/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef\n", ""
            return 0, "/pdk/sky130A/libs.tech/magic/sky130A.tcl\n", ""
        return super().sh(cmd, timeout)


def _project(tmp_path: Path, netlist: str, block: str = "blk") -> Path:
    d = tmp_path / "proj" / "phase3" / "analog" / block
    d.mkdir(parents=True)
    (d / f"{block}.sp").write_text(netlist)
    return tmp_path / "proj"


def _install(monkeypatch, stage: FakeStage):
    monkeypatch.setattr(A5E, "Stage", lambda container, host_tmp: (
        setattr(stage, "host_tmp", host_tmp) or stage))


def _run(monkeypatch, project: Path, stage: FakeStage, *extra):
    _install(monkeypatch, stage)
    out = project / "emit.json"
    rc = A5E.main([str(project), "--block", "blk", "--container", "c",
                   "--pdk-root", "/pdk", "--family", "x",
                   "--gencell-tcl", "/pdk/x-fet.tcl",
                   "--drc-tech", "/pdk/x-drc.tech",
                   "--json", str(out), *extra])
    return rc, json.loads(out.read_text()) if out.is_file() else {}


@pytest.mark.parametrize("container", ["", "selected_runtime"])
@pytest.mark.parametrize("explicit_root", [None, "/declared pdk"])
def test_cli_uses_the_selected_runtime_pdk_root(tmp_path, monkeypatch, container,
                                              explicit_root):
    class RuntimeRootStage(FakeStage):
        def sh(self, cmd, timeout=900):
            if cmd == 'printf "%s" "${PDK_ROOT:-}"':
                self.commands.append(cmd)
                return 0, "/runtime pdk", ""
            return super().sh(cmd, timeout)

    project = _project(tmp_path, ".subckt blk a b\n.ends blk\n")
    stage = RuntimeRootStage(pdk=False)
    _install(monkeypatch, stage)
    monkeypatch.setenv("PDK_ROOT", "/different host pdk")
    report = project / "emit.json"
    args = [str(project), "--block", "blk", "--container", container,
            "--family", "x", "--json", str(report)]
    if explicit_root is not None:
        args += ["--pdk-root", explicit_root]

    assert A5E.main(args) == A5E.RC_ENV_UNAVAILABLE
    result = json.loads(report.read_text())
    expected = explicit_root or "/runtime pdk"
    assert expected + "/x/libs.tech/magic/x-fet.tcl" in result["reason"]
    assert "/different host pdk" not in result["reason"]
    if explicit_root is not None:
        assert 'printf "%s" "${PDK_ROOT:-}"' not in stage.commands


@pytest.mark.parametrize("root_rc,root", [(0, ""), (7, "/unusable runtime root")])
def test_cli_without_a_runtime_pdk_root_reports_the_missing_input(tmp_path, monkeypatch,
                                                               root_rc, root):
    class MissingRootStage(FakeStage):
        def sh(self, cmd, timeout=900):
            if cmd == 'printf "%s" "${PDK_ROOT:-}"':
                self.commands.append(cmd)
                return root_rc, root, "runtime query failed" if root_rc else ""
            return super().sh(cmd, timeout)

    project = _project(tmp_path, ".subckt blk a b\n.ends blk\n")
    stage = MissingRootStage()
    _install(monkeypatch, stage)
    monkeypatch.setenv("PDK_ROOT", "/different host pdk")
    report = project / "emit.json"
    rc = A5E.main([str(project), "--block", "blk", "--container", "selected_runtime",
                   "--family", "x", "--json", str(report)])

    assert rc == A5E.RC_ENV_UNAVAILABLE
    result = json.loads(report.read_text())
    assert result["result"] == "ENV_UNAVAILABLE"
    assert "selected runtime declares no PDK_ROOT" in result["reason"]
    assert not any(command.startswith("cat ") for command in stage.commands)
    assert not (project / "phase3/analog/blk/layout.mag").exists()


def test_cli_preserves_explicit_magicrc_and_gencell_paths(tmp_path, monkeypatch):
    project = _project(tmp_path, LEGAL_NARROW)
    stage = FakeStage()

    _run(monkeypatch, project, stage, "--magicrc", "/override/init file.magicrc",
         "--gencell-tcl", "/override/custom-fet.tcl")

    assert any("cat " in command and "/override/custom-fet.tcl" in command
               for command in stage.commands)
    assert any("magic -dnull" in command and "/override/init file.magicrc" in command
               for command in stage.commands)


@pytest.mark.parametrize("family", ["x", "ihp-sg13g2"])
@pytest.mark.parametrize("omitted", [None, "magicrc", "gencell-tcl", "drc-tech",
                                    "magic-tech"])
def test_cli_complete_explicit_assets_do_not_require_a_pdk_root(tmp_path, monkeypatch,
                                                              family, omitted):
    project = _project(tmp_path, LEGAL_NARROW)
    stage = FakeStage()
    _install(monkeypatch, stage)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    report = project / "emit.json"
    args = [str(project), "--block", "blk", "--container", "selected_runtime",
            "--family", family, "--json", str(report)]
    assets = {"magicrc": "/pdk/x.magicrc", "gencell-tcl": "/pdk/x-fet.tcl",
              "drc-tech": "/pdk/x-drc.tech", "magic-tech": "/pdk/x.tech",
              "tech-lef": "/pdk/tech.lef"}
    for name, path in assets.items():
        if name != omitted:
            args += ["--" + name, path]

    rc = A5E.main(args)
    result = json.loads(report.read_text())

    if omitted is None:
        assert rc == A5E.RC_OK, result
        assert (project / "phase3/analog/blk/layout.mag").is_file()
        assert result["blocks"]["blk"]["pdk_sources"]["gencell_tcl"] == assets["gencell-tcl"]
        assert not any("/" + family + "/" in command for command in stage.commands)
    else:
        assert rc == A5E.RC_ENV_UNAVAILABLE
        assert "selected runtime declares no PDK_ROOT" in result["reason"]
        assert not any(command.startswith("cat ") for command in stage.commands)


@pytest.mark.parametrize("family", ["x", "ihp-sg13g2"])
def test_cli_explicit_required_assets_preserve_optional_missing_tech_lef(tmp_path,
                                                                      monkeypatch,
                                                                      family):
    project = _project(tmp_path, LEGAL_NARROW)
    stage = FakeStage()
    _install(monkeypatch, stage)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    report = project / "emit.json"

    rc = A5E.main([str(project), "--block", "blk", "--container", "selected_runtime",
                   "--family", family, "--json", str(report),
                   "--magicrc", "/pdk/x.magicrc", "--gencell-tcl", "/pdk/x-fet.tcl",
                   "--drc-tech", "/pdk/x-drc.tech", "--magic-tech", "/pdk/x.tech"])

    result = json.loads(report.read_text())
    assert rc == A5E.RC_OK, result
    assert (project / "phase3/analog/blk/layout.mag").is_file()
    assert result["blocks"]["blk"]["pins_basis"]["result"] == "NOT_DETERMINED"
    assert not any("/" + family + "/" in command for command in stage.commands)


def test_default_ciel_resolver_uses_consolidated_pdk_files():
    stage = CielSky130Stage()
    facts, why = A5E.read_pdk(stage, "/pdk", "sky130A", None, None)
    assert facts is not None, why
    assert facts.sources["gencell_tcl"].endswith("/sky130A.tcl")
    assert facts.sources["drc_tech"].endswith("/sky130A.tech")
    assert facts.sources["tech_lef"].endswith("/sky130_fd_sc_hd__nom.tlef")
    assert facts.m1_space_um == 0.18


class _RealFilesystemStage:
    """Run resolver probes through a real bash filesystem, not canned output."""

    def __init__(self):
        self.commands = []

    def sh(self, cmd, timeout=120):
        self.commands.append(cmd)
        cp = subprocess.run(["bash", "-lc", cmd], capture_output=True,
                             text=True, timeout=timeout)
        return cp.returncode, cp.stdout, cp.stderr


@pytest.mark.parametrize("family", ["gf180mcuD", "gf180mcu"])
def test_ciel_tech_lef_glob_expands_on_real_filesystem(tmp_path, family):
    """A registry wildcard reaches bash and keeps sorted-first semantics."""
    pdk_root = tmp_path / "pdk root with spaces"
    root = (pdk_root / "ciel" / "gf180mcu" / "versions" / "v1"
            / "gf180mcuD" / "libs.ref" / "gf180mcu_fd_sc_mcu7t5v0"
            / "techlef")
    root.mkdir(parents=True)
    first = root / "gf180mcu_fd_sc_mcu7t5v0__nom.tlef"
    second = root / "zz__nom.tlef"
    first.write_text("VERSION 5.8 ;\n")
    second.write_text("VERSION 5.8 ;\n")
    stage = _RealFilesystemStage()

    got = A5E._resolved_tech_lef(stage, str(pdk_root), family)

    assert got == str(first)
    assert any("ls -1d " in c and "*__nom.tlef" in c
               for c in stage.commands), stage.commands


def test_pin_layers_align_lef_routing_with_magic_metal_identity():
    """Sky130's leading li1 does not become the writer's metal1 level."""
    lef = "\n".join(
        f"LAYER {name}\n TYPE ROUTING ;\n DIRECTION {direction} ;\n"
        f"END {name}"
        for name, direction in (
            ("li1", "VERTICAL"), ("met1", "HORIZONTAL"),
            ("met2", "VERTICAL"), ("met3", "HORIZONTAL"),
            ("met4", "VERTICAL"), ("met5", "HORIZONTAL")))
    magic = "\n".join(
        ["tech", "planes"]
        + [f"  metal{i},m{i},met{i}" for i in range(1, 6)]
        + ["end", "types"]
        + [f"  metal{i} m{i} met{i} metal{i}" for i in range(1, 6)]
        + ["end"])
    layers = A5L.layer_identity(magic, "Magic layer fixture")

    signal, supply, basis = A5E.pin_layers(
        A5E.tech_lef_layers(lef), [1, 2, 3, 4, 5], layers)

    assert basis["leading_non_magic_routing_layers"] == ["li1"]
    assert basis["routing_layers"] == ["met1", "met2", "met3", "met4", "met5"]
    assert (signal, supply) == (3, 4)
    assert basis["signal_layer"] == "met3"
    assert basis["supply_layer"] == "met4"


def test_pin_spec_metadata_uses_the_same_trimmed_lef_table():
    """LEF names in the record follow the Magic-aligned levels."""
    lef = "\n".join(
        f"LAYER {name}\n TYPE ROUTING ;\n DIRECTION {direction} ;\n"
        f"END {name}"
        for name, direction in (
            ("li1", "VERTICAL"), ("met1", "HORIZONTAL"),
            ("met2", "VERTICAL"), ("met3", "HORIZONTAL"),
            ("met4", "VERTICAL"), ("met5", "HORIZONTAL")))
    magic = "\n".join(
        ["tech", "planes"]
        + [f"  metal{i},m{i},met{i}" for i in range(1, 6)]
        + ["end", "types"]
        + [f"  metal{i} m{i} met{i} metal{i}" for i in range(1, 6)]
        + ["end"])
    facts = A5E.PdkFacts()
    facts.tech_lef = A5E.tech_lef_layers(lef)
    facts.layers = A5L.layer_identity(magic, "Magic layer fixture")
    facts.sources["tech_lef"] = "/pdk/sky130.tlef"
    facts.tech_lef_sha256 = "fixture"
    geo = A5E.Geo(A5L.deck_rules(DRC_TECH), 0.18, 100, 0.30, 0.15)

    spec, basis = A5E.pin_spec_for(
        ["vdd", "vout"], {"vdd": "vdd"}, {}, facts, geo)

    assert basis["routing_layers"] == ["met1", "met2", "met3", "met4", "met5"]
    assert spec["ports"]["vdd"]["lef_layer"] == "met4"
    assert spec["ports"]["vout"]["lef_layer"] == "met3"


def test_pin_stack_boxes_supports_a_direct_metal2_signal_pin():
    """A signal selected on metal2 has no via sequence to enumerate."""
    geo = SimpleNamespace(
        via_pad={1: 13, 2: 14},
        long_half={2: 2},
        wire={2: 30},
        rules_via_space=lambda _k: 1,
    )

    paint, bars = A5E._pin_stack_boxes(100, 200, 2, 2, geo, 1)

    assert bars[2] == (85, 185, 115, 215)
    assert paint == [("metal2", bars[2])]


def test_pin_site_without_a_clear_position_is_refused_not_drawn():
    """A pin fallback must not manufacture a known cross-net short."""
    plan = A5E.Plan()

    class NoClear:
        def clear(self, *_args):
            return False

    geo = SimpleNamespace(
        via_pad={1: 13, 2: 14},
        long_half={2: 2, 3: 2},
        wire={2: 30, 3: 30},
        space={2: 4, 3: 4},
        default_space=4,
        rules_via_space=lambda _k: 1,
    )
    pin_spec = {"ports": {"sig": {
        "index": 1, "rail": False, "level": 3,
        "direction": "HORIZONTAL", "width_lam": 10, "cuts": 1,
        "lef_layer": "met3", "lef_type": "ROUTING", "use": "signal",
    }}}

    with pytest.raises(A5E.Refusal, match="pin_site_clearance"):
        A5E._draw_pins(plan, ["sig"], {"sig": (100, 100, 200, 120)},
                       pin_spec, geo, NoClear(), 500, 16)
    assert plan.shapes == []


# A device the PDK permits and this emitter has never drawn: the round-20
# geometry, `w=1.0u l=0.5u`, against a PDK wmin of 0.15 um.
LEGAL_NARROW = ".subckt blk d g s b\nxm1 d g s b xx_lv_nmos w=1u l=0.5u\n.ends\n"


# ══ ARM A (I1) — a legal geometry is DRAWN, whatever this emitter has seen ══
def test_arm_a_a_legal_narrow_device_is_drawn_not_refused(tmp_path,
                                                          monkeypatch):
    """THE arm that matters. Round 20's generator refused `w=1.0u l=0.5u`
    against a PDK wmin of 0.15 um because its notion of drawable was the set
    of widths it had probed. An emitter that refuses everything also refuses
    the bug, so this test is the one that keeps the others honest."""
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, FakeStage())
    assert rc == A5E.RC_OK, doc
    rep = doc["blocks"]["blk"]
    assert rep["result"] == "OK", rep
    assert (project / "phase3" / "analog" / "blk" / "layout.mag").is_file()
    assert (project / "phase3" / "analog" / "blk"
            / "layout_provenance.json").is_file()


def test_arm_a_there_is_no_width_list_anywhere_in_the_emitter():
    """The defect was a LIST of drawable widths. The fix is not a longer
    list; it is the absence of one. Every geometry bound this program applies
    must arrive from the PDK at run time."""
    src = Path(A5E.__file__).read_text()
    body = "\n".join(ln for ln in src.splitlines()
                     if not ln.lstrip().startswith("#"))
    body = re.sub(r'""".*?"""', "", body, flags=re.S)
    for name in ("wmin", "lmin"):
        for m in re.finditer(rf"{name}\s*=\s*([0-9.]+)", body):
            pytest.fail(f"{name} is hard-coded to {m.group(1)} in the emitter")


def test_arm_a_a_width_beyond_the_probed_set_still_resolves_its_limits():
    """`limits_for` answers from the PDK for any width, because it never
    looks at a width at all — it looks the MODEL up."""
    facts = A5E.PdkFacts()
    facts.mos_limits = A5L.fet_limits(FET_TCL)
    facts.gencells = A5L.gencell_defaults(FET_TCL, "/pdk/x-fet.tcl")
    facts.sources["gencell_tcl"] = "/pdk/x-fet.tcl"
    lmin, wmin, src = facts.limits_for("xx_lv_nmos")
    assert (lmin, wmin) == (0.13, 0.15)
    assert src == "/pdk/x-fet.tcl"
    # Every MOS the PDK declares must be answered, not only some of them.
    # MEASURED on ihp-sg13g2: keying the limits on the model name that
    # happens to appear on the same line as `lmin` files the high-voltage
    # block's numbers under the LOW-voltage model (they share a `compatible`
    # list) and answers for NO high-voltage model at all — 2 of 4, and the
    # LDO in the measured design is built entirely from the 2 that were
    # missing. The declaring `proc` is the owner.
    got = A5L.fet_limits(FET_TCL)
    assert got == {"xx_lv_nmos": (0.13, 0.15),
                   "xx_hv_nmos": (0.45, 0.15)}, got


# ══ ARM B (I2) — refused BY NAME, with the rule and the FILE, before probe ══
SUBMIN = ".subckt blk d g s b\nxm1 d g s b xx_lv_nmos w=0.1u l=0.5u\n.ends\n"


def test_arm_b_sub_minimum_is_refused_by_name_with_the_rule_and_the_file(
        tmp_path, monkeypatch):
    project = _project(tmp_path, SUBMIN)
    stage = FakeStage()
    rc, doc = _run(monkeypatch, project, stage)
    assert rc == A5E.RC_FORBIDDEN
    rep = doc["blocks"]["blk"]
    assert rep["result"] == "FORBIDDEN"
    said = " ".join(rep["refusals"])
    assert "m1" in said                    # the DEVICE, by name
    assert "w=0.1" in said                 # the VALUE
    assert "wmin=0.15" in said             # the RULE
    assert "xx_lv_nmos" in said            # the MODEL
    assert "/pdk/x-fet.tcl" in said        # the FILE the rule came from


def test_arm_b_the_refusal_happens_before_any_probe(tmp_path, monkeypatch):
    """`before any probe` is part of the contract, not a nicety: a probe of a
    forbidden device is a tool error whose message is about Magic, not about
    the rule that was broken."""
    project = _project(tmp_path, SUBMIN)
    stage = FakeStage()
    _run(monkeypatch, project, stage)
    assert not any("magic -dnull" in c for c in stage.commands), stage.commands


def test_arm_b_no_assertion_tuple_reaches_the_caller(tmp_path, monkeypatch):
    """Round 20's shape was `AssertionError: ('mp_mkp1', 'no leg tap level')`.
    A tuple is not a refusal a reader can act on, and `assert` vanishes under
    `python -O`."""
    project = _project(tmp_path, SUBMIN)
    stage = FakeStage()
    _install(monkeypatch, stage)
    rc = A5E.main([str(project), "--block", "blk", "--container", "c",
                   "--pdk-root", "/pdk", "--family", "x",
                   "--gencell-tcl", "/pdk/x-fet.tcl",
                   "--drc-tech", "/pdk/x-drc.tech"])
    assert rc == A5E.RC_FORBIDDEN
    src = Path(A5E.__file__).read_text()
    src = re.sub(r'""".*?"""', "", src, flags=re.S)
    assert not re.search(r"^\s*assert\b", src, re.M), \
        "the emitter must refuse by message, never by assertion"


# ══ ARM C (I3) — the whole structure, on the grid, maximum not first hit ══
# One ring leg, and the terminals it must clear. In round 20 the scan started
# at the bulk label and walked UP; that label sits BELOW this leg, so two
# thirds of it was never examined.
LEG = [(-103, -78, -87, 78)]
PADS = [(-59, -15, -29, 15), (29, -15, 59, 15), (-15, 57, 15, 87)]


def test_arm_c_the_scan_reaches_the_end_of_the_leg_the_old_one_never_saw():
    got = A5E.choose_tap(LEG, PADS, [], pad_half=15)
    assert got is not None
    x, y, clear, rows_ok = got
    lo, hi = -78 + 15, 78 - 15
    assert lo <= y <= hi
    # the position taken is the MAXIMUM over the whole leg, not the first
    # position that clears some threshold
    best = max(
        min(A5E.box_separation((x0 - 15, yy - 15, x0 + 15, yy + 15), p) + 30
            for p in PADS)
        for x0 in (-95,) for yy in range(lo, hi + 1))
    assert clear == best


def test_arm_c_the_search_is_on_the_pdk_grid_not_a_stride():
    """A 25-lambda stride anchored on the bulk label missed the one legal
    band by ONE lambda. Every integer position on the bar is a candidate, so
    a one-lambda band cannot be stepped over: shrink the legal window to a
    single lambda and the scan still finds it."""
    pads = [(-120, -78, -70, 38), (-120, 44, -70, 200)]
    got = A5E.choose_tap([(-103, -78, -87, 78)], pads, [], pad_half=1)
    assert got is not None and got[1] == 41, got
    # a 25-lambda stride anchored at the leg's bottom steps straight over it
    assert 41 not in range(-77, 78, 25)


def test_arm_c_every_bar_of_the_ring_is_a_candidate_not_only_one():
    """Round 20 looked at the leftmost vertical leg alone. A ring has four
    bars, and the clearest position may be on any of them."""
    ring = [(-103, -78, -87, 78), (87, -78, 103, 78),
            (-103, 78, 103, 94), (-103, -94, 103, -78)]
    blocked = [(-120, -100, -70, 100)]     # the left leg is unusable
    got = A5E.choose_tap(ring, blocked, [], pad_half=8)
    assert got is not None and got[0] > 0, got


def test_arm_c_a_ring_too_small_to_tap_is_refused_by_name(tmp_path,
                                                          monkeypatch):
    """I5's other half: a structure that cannot host the connection at all.
    `choose_tap` returns None and the caller raises a NAMED refusal carrying
    what it measured — not an assertion."""
    assert A5E.choose_tap([(0, 0, 4, 4)], [], [], pad_half=15) is None


# ══ ARM D (I4) — drawn and RECORDED, never refused and never silent ══
def _arm_d_min_area_stage(*, blocked):
    # Reuse the unrouted 28x30-lambda island and 0.144um2 source rule.
    # The old TIGHT_CHILD cannot route without a colliding compact fallback,
    # so it exercises a legitimate refusal before any shortfall is reported.
    from test_analog_a5_pins_and_min_area import FLOATING_CHILD, DRC_TECH as deck

    child = FLOATING_CHILD
    if blocked:
        # Native M2 bars leave exactly 21 lambda around the island. Any
        # growth or bridge must cross another conductor or violate M2.b.
        child = child.replace(
            "<< metal2 >>\n",
            "<< metal2 >>\nrect -110 -256 110 -216\n"
            "rect -110 -72 110 -32\nrect -110 -216 -70 -72\n"
            "rect 70 -216 110 -72\n")

    class MinAreaStage(FakeStage):
        def sh(self, cmd, timeout=900):
            rc, text, err = super().sh(cmd, timeout)
            if cmd.startswith("cat ") and cmd.endswith("-drc.tech"):
                text = deck + (
                    ' spacing allm2 allm2 210 touching_ok '
                    '"Metal2 spacing < 0.21um (M2.b)"\n')
            return rc, text, err

    return MinAreaStage(child=child)


def test_arm_d_a_shortfall_is_drawn_and_recorded_as_a_structured_record(
        tmp_path, monkeypatch):
    """An unrepairable island is drawn and recorded; a repairable one grows."""
    from test_analog_a5_pins_and_min_area import (
        _device_origin, _island_component_area)

    for blocked in (True, False):
        project = _project(tmp_path / str(blocked), LEGAL_NARROW)
        stage = _arm_d_min_area_stage(blocked=blocked)
        rc, doc = _run(monkeypatch, project, stage)
        rep = doc["blocks"]["blk"]
        assert rc != A5E.RC_REFUSED, doc
        assert rep["result"] != "REFUSED"
        records = [d for d in rep["deviations"]
                   if d["quantity"] == "device_metal_island_area_lambda2"]
        census = rep["floating_device_metal"]
        assert (census["examined"], census["below_min_area"],
                census["left"], census["grown"]) == (1, 1, int(blocked),
                                                     int(not blocked))
        script = stage.scripts["a5layout_blk.tcl"]
        area = _island_component_area(script, _device_origin(script))
        if blocked:
            # The native cage also meets the routed bulk conductor: retain
            # the independent blocking-short assertion, never waive it.
            assert (rc, rep["result"]) == (A5E.RC_FORBIDDEN, "SHORTED"), doc
            assert A5E.blocking_shorts(rep["deviations"]), rep["deviation_summary"]
            assert len(records) == 1, rep["deviation_summary"]
            rec = records[0]
            for field in ("device", "model", "w", "l", "quantity", "required",
                          "achieved", "shortfall", "adjudicator"):
                assert field in rec, field
            assert rec["device"] == "m1" and rec["model"] == "xx_lv_nmos"
            assert (rec["w"], rec["l"]) == (1.0, 0.5)
            assert (rec["required"], rec["achieved"], rec["shortfall"]) == (1440, 840, 600)
            assert rec["shortfall"] == rec["required"] - rec["achieved"] > 0
            assert "A6" in rec["adjudicator"]
            assert area == rec["achieved"]
            assert census["patches"] == []
        else:
            assert (rc, rep["result"]) == (A5E.RC_OK, "OK"), doc
            assert not A5E.blocking_shorts(rep["deviations"])
            assert records == []
            assert area >= 1440, area
        assert (project / "phase3" / "analog" / "blk" / "layout.mag").is_file()


def test_arm_d_the_emitter_never_prints_a_drc_verdict_of_its_own(tmp_path,
                                                                monkeypatch):
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, FakeStage(child=TIGHT_CHILD))
    blob = json.dumps(doc)
    assert not re.search(r"\bDRC (CLEAN|PASS|FAIL)\b", blob), blob[:400]
    assert "violations" not in blob


def test_arm_d_the_floor_is_never_lowered_to_make_the_emitter_pass(tmp_path,
                                                                  monkeypatch):
    """Both the tap floor and the source minimum-area floor stay unchanged."""
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, _arm_d_min_area_stage(blocked=True))
    rep = doc["blocks"]["blk"]
    assert (rc, rep["result"]) == (A5E.RC_FORBIDDEN, "SHORTED"), doc
    assert rep["m1_space_um"] == 0.18
    terms = rep["tap_clearance_um"]["terms"]
    assert terms["m1_space_um"] == 0.18
    assert terms["tap_pad_half_um"] == terms["terminal_pad_half_um"] == 0.15
    want = terms["m1_space_um"] + 2 * terms["tap_pad_half_um"]
    assert rep["tap_clearance_um"]["value"] == pytest.approx(want)
    assert want == pytest.approx(0.48)
    source_area = rep["deck_rules"]["metal_area_um2"]["2"]
    assert source_area == 0.144
    records = [d for d in rep["deviations"]
               if d["quantity"] == "device_metal_island_area_lambda2"]
    assert len(records) == 1, rep["deviation_summary"]
    rec = records[0]
    assert rec["required"] == source_area * rep["lambda_per_um"] ** 2 == 1440
    assert (rec["achieved"], rec["shortfall"]) == (840, 600)
    assert rec["required"] > rec["achieved"]


def test_arm_d_a_clean_block_records_no_deviation_at_all(tmp_path,
                                                         monkeypatch):
    """The other direction of the same measurement: the record must be able
    to be EMPTY, or a deviation list says nothing."""
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, FakeStage())
    rep = doc["blocks"]["blk"]
    assert rep["result"] == "OK"
    assert [d for d in rep["deviations"]
            if d["quantity"] == "bulk_tap_clearance_lambda"] == []


# ══ ARM E (I5) — ENV_UNAVAILABLE, NAMED, non-zero, and NO layout.mag ══
@pytest.mark.parametrize("stage,tool,needle", [
    (FakeStage(open_ok=False), "docker/container", "container"),
    (FakeStage(magic=False), "magic", "magic"),
    (FakeStage(pdk=False), "pdk", "-fet.tcl"),
    (FakeStage(drc=False), "pdk", "-drc.tech"),
])
def test_arm_e_an_absent_capability_is_named_and_writes_nothing(
        tmp_path, monkeypatch, stage, tool, needle):
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, stage)
    assert rc == A5E.RC_ENV_UNAVAILABLE
    assert doc["result"] == "ENV_UNAVAILABLE"
    assert doc["tool"] == tool
    assert "ENV_UNAVAILABLE" in doc["reason"]
    assert needle in doc["reason"], doc["reason"]
    assert not (project / "phase3" / "analog" / "blk" / "layout.mag").exists()


def test_arm_e_a_pdk_that_cannot_be_read_is_absent_never_a_default(
        tmp_path, monkeypatch):
    """The limits are DERIVED. A default would be a number nobody measured,
    and it would draw a device the PDK may not permit."""
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, FakeStage(pdk=False))
    assert rc == A5E.RC_ENV_UNAVAILABLE
    assert "never a default" in doc["reason"]


def test_arm_e_magic_reporting_success_without_the_artefact_is_not_success(
        tmp_path, monkeypatch):
    project = _project(tmp_path, LEGAL_NARROW)
    rc, doc = _run(monkeypatch, project, FakeStage(layout=False))
    assert rc == A5E.RC_REFUSED
    assert doc["blocks"]["blk"]["result"] == "NO_ARTEFACT"


def test_arm_e_a_model_the_pdk_has_no_gencell_for_is_named(tmp_path,
                                                           monkeypatch):
    project = _project(
        tmp_path,
        ".subckt blk a b\nxq1 a b not_in_this_pdk w=1u l=1u\n.ends\n")
    rc, doc = _run(monkeypatch, project, FakeStage())
    assert rc == A5E.RC_REFUSED
    rep = doc["blocks"]["blk"]
    assert rep["result"] == "NO_GENCELL"
    assert "not_in_this_pdk" in rep["reason"]
    assert "does not invent a device" in rep["reason"]


# ══ what the PRODUCER must hand the rest of the flow ══
def test_the_provenance_names_the_producer_the_limits_and_their_files(
        tmp_path, monkeypatch):
    project = _project(tmp_path, LEGAL_NARROW)
    _run(monkeypatch, project, FakeStage())
    prov = json.loads((project / "phase3" / "analog" / "blk"
                       / "layout_provenance.json").read_text())
    assert prov["producer"] == "analog_a5_layout_emit"
    assert prov["version"] and prov["version"] != "unknown"
    assert prov["block"] == "blk"
    assert prov["devices"] == 1
    assert prov["pdk_limits"]["xx_lv_nmos"]["source"] == "/pdk/x-fet.tcl"
    assert prov["pdk_sources"]["drc_tech"] == "/pdk/x-drc.tech"
    assert isinstance(prov["deviations"], list)
    # the numbers the PDK does NOT state are declared as the generator's own
    assert prov["generator_geometry_um"]["wire_width"]
    assert prov["generator_geometry_um"]["via_pad_half"]


def test_the_layout_the_emitter_writes_passes_the_a5_gate(tmp_path,
                                                          monkeypatch):
    """`analog_a5_layout_check` must keep passing UNCHANGED on this
    producer's output — it is the gate that rejects an empty or stub-marked
    layout, and a producer that needs the gate relaxed has produced nothing."""
    import analog_a5_layout_check as A5C
    project = _project(tmp_path, LEGAL_NARROW)
    _run(monkeypatch, project, FakeStage())
    text = (project / "phase3" / "analog" / "blk" / "layout.mag").read_text()
    assert A5C._mag_geometry_count(text) > 0, text[:400]
    has_geo, why = A5C._layout_has_real_geometry(
        project / "phase3" / "analog" / "blk" / "layout.mag")
    assert has_geo, why


def test_the_netlist_is_the_only_design_input_that_is_opened(tmp_path,
                                                             monkeypatch):
    """Section 4.05: the A3 netlist is design INPUT; no oracle, golden or
    harness artefact is ever read. The only paths this program opens are the
    netlist, the PDK files, and its own outputs."""
    project = _project(tmp_path, LEGAL_NARROW)
    bdir = project / "phase3" / "analog" / "blk"
    (bdir / "golden.gds").write_bytes(b"x" * 100)
    (bdir / "oracle.sp").write_text("* not for you\n")
    opened: list = []
    real_open = Path.read_text

    def spy(self, *a, **k):
        opened.append(str(self))
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", spy)
    _run(monkeypatch, project, FakeStage())
    for path in opened:
        assert "golden" not in path and "oracle" not in path, path


def test_the_emitter_names_no_pdk_family_and_no_design():
    """chip-AGNOSTIC, and PDK-family agnostic in the logic. The family and
    root are ARGUMENTS; the numbers come out of files the PDK ships."""
    src = Path(A5E.__file__).read_text()
    body = re.sub(r'""".*?"""', "", src, flags=re.S)
    body = "\n".join(ln for ln in body.splitlines()
                     if not ln.lstrip().startswith("#"))
    body = body.replace('default="ihp-sg13g2"', "")
    for token in ("sg13", "sky130", "gf180", "ihp", "nangate", "asap7"):
        assert token not in body.lower(), f"{token} appears in the logic"


# ══ THE RUNNER: A5 now has a producer where it had a stub ══
class _Ran:
    """Records the argv the runner dispatched, and answers as asked."""

    def __init__(self, *, emit_rc=0, emit_out="", gate_rc=0, writes=None,
                 layout=None):
        self.argv: list = []
        self.emit_rc, self.emit_out = emit_rc, emit_out
        self.gate_rc, self.writes, self.layout = gate_rc, writes, layout

    def run(self, *args, **kw):
        # FAITHFUL DOUBLE — refuse exactly what the real `_progress_run.run`
        # refuses. A `**kw` stand-in is MORE PERMISSIVE than the real function:
        # it swallows an argument the real one has no parameter for, so the test
        # stays green while production raises TypeError. Binding the REAL
        # signature means the NEXT argument that drifts is caught too.
        import inspect as _inspect
        import subprocess as _sp
        import _progress_run as _real_pr
        _inspect.signature(_real_pr.run).bind(*args, **kw)
        argv = args[0]
        self.argv.append([str(a) for a in argv])
        name = Path(argv[1]).name
        if name == "analog_a5_layout_emit.py":
            if self.writes:
                self.writes()
            return _sp.CompletedProcess(argv, self.emit_rc, self.emit_out, "")
        if name == "analog_a5_layout_check.py":
            # the real gate answers rc=2 when the artefact is not there, and
            # that rc is what routes the runner to the producer at all
            if self.layout is not None and not self.layout.is_file():
                return _sp.CompletedProcess(argv, 2, "",
                                            "A5_LAYOUT_MISSING")
            return _sp.CompletedProcess(argv, self.gate_rc, "PASS: gate\n", "")
        return _sp.CompletedProcess(argv, 2, "", "artefact missing")


def _runner_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "phase3" / "analog" / "b").mkdir(parents=True)
    return proj


def test_the_runner_dispatches_the_emitter_at_a5(tmp_path, monkeypatch):
    """The producer is invoked where A4's real sweep is: after the gate has
    said the artefact is missing, and BEFORE any stub fallback."""
    import analog_one_shot_runner as AOSR
    proj = _runner_project(tmp_path)
    lay = proj / "phase3" / "analog" / "b" / "layout.mag"
    ran = _Ran(layout=lay, writes=lambda: lay.write_text("magic\nuse c i\n"))
    monkeypatch.setattr(AOSR, "_pr", ran)
    res = AOSR.step_for_block(proj, {"name": "b"}, "A5_layout", None)
    dispatched = [a for a in ran.argv
                  if Path(a[1]).name == "analog_a5_layout_emit.py"]
    assert dispatched, ran.argv
    assert "--block" in dispatched[0] and "b" in dispatched[0]
    assert "--container" in dispatched[0]
    assert res.status == "PASS", res
    assert "analog_a5_layout_emit" in res.detail


def test_the_runner_no_longer_has_a_stub_for_a5(tmp_path):
    """The `"x" * 400` padded `layout.mag` is gone, and nothing may put it
    back: it is the thing that stood where A5's producer should have been."""
    import analog_one_shot_runner as AOSR
    written = AOSR._emit_deterministic_stub(tmp_path, "b", "A5_layout")
    assert written == []
    assert not (tmp_path / "phase3" / "analog" / "b" / "layout.mag").exists()


def test_an_unreachable_tool_is_reported_by_name_and_writes_no_layout(
        tmp_path, monkeypatch):
    """The whole point of removing the stub. A run with no Magic must say
    which tool is missing — never leave a fabricated layout.mag behind, and
    never report an anonymous 'artefact missing'."""
    import analog_one_shot_runner as AOSR
    proj = _runner_project(tmp_path)
    said = json.dumps(
        {"result": "ENV_UNAVAILABLE", "tool": "magic",
         "reason": "ENV_UNAVAILABLE: `magic` is not on PATH in vibeic-eda."})
    ran = _Ran(layout=proj / "phase3" / "analog" / "b" / "layout.mag",
               emit_rc=2, emit_out=said)
    monkeypatch.setattr(AOSR, "_pr", ran)
    res = AOSR.step_for_block(proj, {"name": "b"}, "A5_layout", None)
    assert res.status == "NOT_MEASURED", res
    assert "ENV_UNAVAILABLE" in res.detail and "magic" in res.detail
    assert not (proj / "phase3" / "analog" / "b" / "layout.mag").exists()


def test_a_layout_that_fails_the_gate_is_a_named_fail_not_a_pass(
        tmp_path, monkeypatch):
    """The producer produces; the GATE still owns the verdict, on the
    artefact that is actually on disk."""
    import analog_one_shot_runner as AOSR
    proj = _runner_project(tmp_path)
    lay = proj / "phase3" / "analog" / "b" / "layout.mag"
    ran = _Ran(layout=lay, gate_rc=1,
               writes=lambda: lay.write_text("magic\n"))
    monkeypatch.setattr(AOSR, "_pr", ran)
    res = AOSR.step_for_block(proj, {"name": "b"}, "A5_layout", None)
    assert res.status == "FAIL", res


# ══ a refusal must not be quiet about what it left behind ══
def test_a_refusal_names_the_layout_an_earlier_run_left_behind(tmp_path,
                                                               monkeypatch):
    """MEASURED on the real PDK: draw a legal device, edit its width below
    the PDK minimum, re-run. The refusal is correct and `layout.mag` is still
    there from the first run — and the A5 gate reads geometry, not
    provenance, so it PASSes that layout for a netlist the PDK forbids.
    Deleting an artefact this run did not write is not this producer's call;
    saying so in the record it owns is."""
    project = _project(tmp_path, LEGAL_NARROW)
    rc, _ = _run(monkeypatch, project, FakeStage())
    assert rc == A5E.RC_OK
    bdir = project / "phase3" / "analog" / "blk"
    assert (bdir / "layout.mag").is_file()

    (bdir / "blk.sp").write_text(SUBMIN)
    rc, doc = _run(monkeypatch, project, FakeStage())
    assert rc == A5E.RC_FORBIDDEN
    rep = doc["blocks"]["blk"]
    assert "layout.mag" in rep["layout_present_before_this_run"]
    assert "EARLIER run" in rep["stale_layout_warning"]
    # and the record on disk agrees with the refusal, not with the old layout
    prov = json.loads((bdir / "layout_provenance.json").read_text())
    assert prov["result"] == "FORBIDDEN"


def test_a_netlist_this_program_cannot_read_is_named_not_a_traceback(
        tmp_path, monkeypatch):
    """A producer the runner calls must not raise out of itself: the runner
    reads its rc and its words, and a traceback is neither."""
    project = _project(tmp_path, "* no subckt anywhere in this file\n")
    rc, doc = _run(monkeypatch, project, FakeStage())
    assert rc == A5E.RC_REFUSED
    rep = doc["blocks"]["blk"]
    assert rep["result"] == "UNREADABLE_NETLIST"
    assert "subckt" in rep["reason"]


def test_mos_override_keeps_native_passive_generators_available():
    class SplitStage(FakeStage):
        def sh(self, cmd, timeout=900):
            if cmd.startswith('ls /override/'):
                return 0, '/override/custom-fet.tcl\n', ''
            return super().sh(cmd, timeout)
    facts, why = A5E.read_pdk(SplitStage(), '/pdk', 'x',
                             '/override/custom-fet.tcl', '/pdk/x-drc.tech')
    assert why == ''
    assert len(facts.gencells) == 3
    assert facts.gencells['rr']['source'] == '/pdk/x-res.tcl'
    assert facts.gencells['xx_lv_nmos']['source'] == '/override/custom-fet.tcl'


@pytest.mark.parametrize('row_limit', [1000, 400])
def test_device_footprint_wraps_without_changing_device_population(tmp_path, monkeypatch, row_limit):
    deck = '.subckt blk d g s b\n' + ''.join(
        f'xm{i} d g s b xx_lv_nmos w=1u l=0.5u\n' for i in range(240)) + '.ends\n'
    project = _project(tmp_path, deck)
    captured = []
    original = A5E.build_plan
    def capture(*args, **kwargs):
        plan = original(*args, **kwargs)
        captured.append(plan)
        return plan
    monkeypatch.setattr(A5E, 'build_plan', capture)
    rc, doc = _run(monkeypatch, project, FakeStage(), '--max-row-width-um', str(row_limit))
    plan = captured[0]
    boxes = [s['box'] for s in plan.device_shapes + plan.shapes]
    width = (max(b[2] for b in boxes) - min(b[0] for b in boxes)) / 100
    assert width <= row_limit + 10, f'physical footprint is still one long row: {width} um'
    assert doc['blocks']['blk']['devices'] == 240
    assert len(plan.placement_rows) > 1
    assert not A5E.net_shorts(plan)


def test_first_rail_reserves_the_selected_high_layer_pin_stack(tmp_path):
    project = _project(tmp_path, LEGAL_NARROW)
    stage = FakeStage()
    stage.host_tmp = tmp_path
    facts, why = A5E.read_pdk(stage, '/pdk', 'x', '/pdk/x-fet.tcl',
                             '/pdk/x-drc.tech')
    assert why == ''
    facts.deck['metal_width_um'][6] = 1.64
    facts.deck['metal_space_um'][6] = 1.64
    facts.deck['via_width_um'][5] = 0.62
    facts.deck['via_surround_um'][(5, 6)] = 0.32
    _, ports, devices = A5E.parse_netlist(
        project / 'phase3/analog/blk/blk.sp')
    lam, cells = A5E.probe(stage, '/pdk/x.magicrc', devices, facts)
    geo = A5E.Geo(facts.deck, facts.m1_space_um, lam, 0.30, 0.15)
    spec = {'ports': {net: {
        'index': index, 'rail': net == 'd',
        'level': 6 if net == 'd' else 4,
        'direction': 'VERTICAL', 'width_lam': 164 if net == 'd' else 30,
        'cuts': 1, 'lef_layer': 'metal6' if net == 'd' else 'metal4',
        'lef_type': 'ROUTING', 'use': 'power' if net == 'd' else 'signal',
    } for index, net in enumerate(ports, 1)}}
    plan = A5E.build_plan(devices, ports, cells, facts, geo, 48, spec)
    boxes = [shape['box'] for shape in plan.shapes + plan.device_shapes]
    bottom = min(box[1] for box in boxes)
    assert bottom >= 0, f'pin stack crosses the die origin by {-bottom / lam} um'
    assert len(plan.placement_rows[0]['devices']) == len(devices)
    assert not A5E.net_shorts(plan)


def test_declared_fingers_have_distinct_probe_geometry():
    plain = {'model': 'unit', 'pars': {'w': 512.0, 'l': 0.5}}
    folded = {'model': 'unit', 'pars': {**plain['pars'], 'ng': 64.0}}
    assert A5E.config_key(plain) != A5E.config_key(folded)


def test_declared_fingers_use_pdk_conversion_with_spice_units():
    import shutil
    tclsh = shutil.which('tclsh')
    if not tclsh:
        pytest.skip('Tcl interpreter is unavailable')
    facts = A5E.PdkFacts()
    facts.gencells['unit'] = {'namespace': 'pdk',
                              'params': ['w', 'l', 'm', 'ng', 'guard']}
    dev = {'model': 'unit', 'pars': {'w': 512.0, 'l': 0.5, 'ng': 64.0}}
    command = A5E.gencell_call(dev, 'd0', facts)
    assert 'pdk::unit_convert' in command
    script = '''
namespace eval pdk {}
namespace eval magic {}
proc pdk::unit_convert {parameters} {
    if {[dict get $parameters w] ne "512u" || [dict get $parameters l] ne "0.5u"} {
        error "converter did not receive original SPICE units"
    }
    dict set parameters w 8
    dict set parameters l 0.5
    return $parameters
}
proc magic::gencell {model instance args} {
    puts [list $model $instance [dict get $args w] [dict get $args l] [dict get $args ng]]
}
'''
    run = subprocess.run([tclsh], input=script + command + '\n',
                         text=True, capture_output=True, check=True)
    assert run.stdout.strip() == 'pdk::unit d0 8 0.5 64', run.stderr
    missing = subprocess.run(
        [tclsh], input='namespace eval magic {}\nnamespace eval pdk {}\n'
        + 'if {[catch {' + command + '} message]} {puts $message}\n',
        text=True, capture_output=True, check=True)
    assert 'PDK conversion is absent for declared fingers' in missing.stdout


def test_unsupported_declared_fingers_are_refused():
    facts = A5E.PdkFacts()
    facts.gencells['unit'] = {'namespace': 'pdk', 'params': ['w', 'l', 'm']}
    dev = {'model': 'unit', 'pars': {'w': 4.0, 'l': 0.5, 'nf': 2.0}}
    with pytest.raises(A5E.Refusal, match='does not declare nf'):
        A5E.gencell_call(dev, 'd0', facts)


def test_power_pin_stack_clears_each_painted_layer_without_colliding_fallback():
    rules = {
        'metal_space_um': {n: .21 for n in range(1, 8)},
        'metal_width_um': {n: .2 for n in range(1, 8)},
        'metal_area_um2': {2: .144, 3: .144},
        'via_width_um': {n: .2 for n in range(1, 7)},
        'via_space_um': {n: .21 for n in range(1, 7)},
        'via_surround_um': {}, 'via_surround_dir_um': {},
        'metal_width_spacing_um': {},
    }
    rules['metal_width_um'][6] = 1.64
    rules['metal_space_um'][6] = 1.64
    geo = A5E.Geo(rules, .21, 100, .3, .15)
    plan = A5E.Plan()
    sites = A5E.Sites([], geo)
    plan.sites = sites
    plan.paint('vss', 'metal2', 0, 85, 2000, 115)
    plan.paint('other_rail', 'metal2', 0, 185, 2000, 215)
    plan.paint('signal', 'metal6', 400, 500, 700, 600)
    pin_spec = {'ports': {'vss': {
        'index': 1, 'rail': True, 'level': 6, 'width_lam': 164,
        'cuts': 1, 'lef_layer': 'metal6', 'lef_type': 'ROUTING', 'use': 'ground',
    }}}
    A5E._draw_pins(plan, ['vss'], {'vss': (0, 85, 2000, 115)},
                   pin_spec, geo, sites, 1000, 69)
    assert not A5E.net_shorts(plan)
    assert not any(row['quantity'] == 'pin_site_clearance' for row in plan.deviations)
    pin = plan.pins[0]
    assert sites.clear(pin['strip_box'], ['metal6'], None, 'vss')


def test_power_pin_without_a_clear_position_is_refused_not_drawn():
    plan = A5E.Plan()

    class NoClear:
        def clear(self, *_args):
            return False

    geo = SimpleNamespace(
        via_pad={2: 14}, long_half={2: 2}, wire={2: 30, 3: 30},
        space={2: 4, 3: 4}, default_space=4,
        rules_via_space=lambda _k: 1,
    )
    spec = {'ports': {'vss': {
        'index': 1, 'rail': True, 'level': 3, 'width_lam': 30,
        'cuts': 1, 'lef_layer': 'metal3', 'lef_type': 'ROUTING', 'use': 'ground',
    }}}
    with pytest.raises(A5E.Refusal, match='pin_site_clearance'):
        A5E._draw_pins(plan, ['vss'], {'vss': (0, 100, 1000, 130)},
                       spec, geo, NoClear(), 1000, 69)
    assert plan.shapes == []


@pytest.mark.parametrize('block_extension', [False, True])
def test_signal_pin_can_extend_its_local_rail_only_through_clear_metal2(block_extension):
    rules = {
        'metal_space_um': {n: .21 for n in range(1, 5)},
        'metal_width_um': {n: .2 for n in range(1, 5)},
        'metal_area_um2': {2: .144, 3: .144},
        'via_width_um': {n: .2 for n in range(1, 4)},
        'via_space_um': {n: .21 for n in range(1, 4)},
        'via_surround_um': {}, 'via_surround_dir_um': {},
        'metal_width_spacing_um': {},
    }
    geo = A5E.Geo(rules, .21, 100, .3, .15)
    plan = A5E.Plan()
    sites = A5E.Sites([], geo)
    plan.sites = sites
    plan.paint('vref', 'metal2', 200, 285, 600, 315)
    plan.paint('power', 'metal4', 0, 0, 1000, 1000)
    plan.paint('extent', 'metal4', 2900, 800, 3000, 900)
    if block_extension:
        plan.paint('other', 'metal2', 620, 285, 3000, 315)
    spec = {'ports': {'vref': {
        'index': 1, 'rail': False, 'level': 4, 'width_lam': 30,
        'cuts': 1, 'use': 'signal',
    }}}
    def draw():
        A5E._draw_pins(plan, ['vref'], {'vref': (200, 285, 600, 315)},
                       spec, geo, sites, 1000, 69)
    if block_extension:
        with pytest.raises(A5E.Refusal, match='pin_site_clearance'):
            draw()
        assert plan.pins == []
    else:
        draw()
        assert len(plan.pins) == 1
        assert plan.pins[0]['strip_box'][0] > 1000
        assert not A5E.net_shorts(plan)
        assert any(row['net'] == 'vref' and row['layer'] == 'metal2'
                   and row['box'][2] > 1000 for row in plan.shapes)


@pytest.mark.parametrize('width', ['0', '-1', 'nan', 'inf'])
def test_invalid_row_width_is_refused_before_native_work(tmp_path, monkeypatch, capsys, width):
    project = _project(tmp_path, LEGAL_NARROW)
    stage = FakeStage()
    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, project, stage, '--max-row-width-um', width)
    assert error.value.code == 2
    assert 'must be finite and positive' in capsys.readouterr().err
    assert stage.commands == []


@pytest.mark.parametrize('obstacle', [None, 'metal2', 'metal6', 'via5'])
def test_multicut_supply_pin_extends_a_short_rail_only_through_clear_metal(obstacle):
    """The EM cut count can outgrow a local rail; its checked bridge must connect."""
    from test_analog_a5_2d_bank import connected

    rules = {
        'metal_space_um': {n: .21 for n in range(1, 7)},
        'metal_width_um': {n: .2 for n in range(1, 7)},
        'metal_area_um2': {2: .144, 3: .144},
        'via_width_um': {n: .2 for n in range(1, 6)},
        'via_space_um': {n: .21 for n in range(1, 6)},
        'via_surround_um': {}, 'via_surround_dir_um': {},
        'metal_width_spacing_um': {},
    }
    rules['metal_width_um'][6] = 1.64
    rules['metal_space_um'][6] = 1.64
    geo = A5E.Geo(rules, .21, 100, .3, .15)
    plan, sites = A5E.Plan(), A5E.Sites([], geo)
    plan.sites = sites
    rail = (200, 985, 300, 1015)
    plan.paint('supply', 'metal2', *rail)
    plan.paint('extent', 'metal1', 1900, 1900, 2000, 2000)
    if obstacle == 'metal2':
        plan.paint('other', obstacle, 322, 985, 2000, 1015)
    elif obstacle:
        plan.paint('other', obstacle, 0, 1500, 2000, 1530)
    before = list(plan.shapes)
    spec = {'ports': {'supply': {
        'index': 1, 'rail': True, 'level': 6, 'width_lam': 164,
        'cuts': 3, 'use': 'power',
    }}}
    _, stack = A5E._pin_stack_boxes(0, 1000, 2, 6, geo, 3)
    assert stack[2][2] - stack[2][0] > rail[2] - rail[0]

    def draw():
        A5E._draw_pins(plan, ['supply'], {'supply': rail},
                       spec, geo, sites, 2000, 69)

    if obstacle:
        with pytest.raises(A5E.Refusal, match='pin_site_clearance'):
            draw()
        assert plan.shapes == before and plan.pins == []
    else:
        draw()
        pin = plan.pins[0]
        assert pin['rail'] and pin['use'] == 'power'
        assert pin['cuts_per_via'] == 3 and pin['width_lam'] >= 164
        assert all(sum(r['layer'] == f'via{k}' for r in plan.shapes) == 3
                   for k in range(2, 6))
        strip = pin['strip_box']
        assert connected(plan, 'supply', ('metal2', 250, 1000),
                         ('metal6', (strip[0] + strip[2]) // 2, 1500))
        assert not A5E.net_shorts(plan)
        assert all(0 <= r['box'][0] < r['box'][2] <= 2000
                   and 0 <= r['box'][1] < r['box'][3] <= 2000
                   for r in plan.shapes)


@pytest.mark.parametrize("matching", ["absent", "null", "groups"])
def test_optional_matching_groups_reach_placement(tmp_path, monkeypatch,
                                                 matching):
    deck = ".subckt blk d g s b\n" + "".join(
        f"xm{i} d g s b xx_lv_nmos w=1u l=0.5u\n" for i in range(1, 5)
    ) + ".ends\n"
    project = _project(tmp_path, deck)
    topo = {"folded_first_stage": None}
    expected = []
    if matching == "null":
        topo["ratio_matching_groups"] = None
    elif matching == "groups":
        topo["ratio_matching_groups"] = [
            {"members": [{"instances": ["m1"]}, {"instances": ["m2"]}]}]
        topo["folded_first_stage"] = {"matched_pairs": [["m3", "m4"]]}
        expected = [["m3", "m4"], ["m1", "m2"]]
    (project / "phase3/analog/blk/topology.json").write_text(json.dumps(topo))
    captured = []
    original = A5E.build_plan

    def capture(*args, **kwargs):
        captured.append(kwargs["placement_groups"])
        return original(*args, **kwargs)

    monkeypatch.setattr(A5E, "build_plan", capture)
    rc, doc = _run(monkeypatch, project, FakeStage(),
                   "--shared-capacitor-escapes", "--left-right-regions")
    assert captured == [expected]
    assert rc == A5E.RC_OK, doc
    assert doc["blocks"]["blk"]["devices"] == 4
    assert (project / "phase3/analog/blk/layout.mag").is_file()


def test_a_device_goes_to_the_first_bank_that_matches():
    plan = {"banks": [{"name": "caps", "devices": ["c_*"], "plane": "above"}, {"name": "rest", "devices": ["*"]}]}
    banks = A5E.floorplan_banks(plan, ["m1", "c_a", "r1"])
    assert [(b["name"], b["members"], b["plane"]) for b in banks] == [
        ("caps", ["c_a"], "above"), ("rest", ["m1", "r1"], "base")]


def test_a_device_no_bank_claims_is_refused():
    with pytest.raises(A5E.Refusal, match="FLOORPLAN_UNCLAIMED_DEVICES: c1"):
        A5E.floorplan_banks({"banks": [{"name": "a", "devices": ["m*"]}]}, ["m1", "c1"])


def test_native_floorplan_receives_a_height_bounded_series_resistor(tmp_path, monkeypatch):
    project = _project(tmp_path, ".subckt blk d g s b\n"
                       "xm1 d g s b xx_lv_nmos w=1u l=0.5u\n"
                       "xr1 d s b rr w=0.5u l=2000u\n.ends blk\n")

    def drawn(stage, magicrc, devs, facts, tag="a5probe"):
        cells = {}
        for dev in devs:
            cell = A5E.parse_cell(CHILD_MAG)
            height = (round(dev["pars"]["l"] * 100) + 290
                      if dev["class"] == "resistor" else 3118)
            cell.update(cell=dev["name"], bbox=(0, 0, 254, height))
            cells[A5E.config_key(dev)] = cell
        return 100, cells

    def native(project, block, blockname, stage, magicrc, facts, args,
               devs, ports, cells, pin_spec, floorplan, report, bdir, lam, geo, refuse):
        chain = [dev for dev in devs if dev.get("folded_from") == "r1"]
        assert len(chain) > 1
        assert sum(round(dev["pars"]["l"] * lam) for dev in chain) == 200000
        assert all(cells[A5E.config_key(dev)]["bbox"][3] <= 3118 for dev in chain)
        assert chain[0]["nets"][0] == "d" and chain[-1]["nets"][1] == "s"
        assert all(a["nets"][1] == b["nets"][0] for a, b in zip(chain, chain[1:]))
        assert report["resistor_folds"][0]["folded"]
        report["result"] = "OK"
        return A5E.RC_OK, report

    monkeypatch.setattr(A5E, "probe", drawn)
    monkeypatch.setattr(A5E, "join_gates_that_need_it", lambda *args: [])
    monkeypatch.setattr(A5E, "_emit_native_routed", native)
    rc, doc = _run(monkeypatch, project, FakeStage(), "--floorplan", "{}")
    assert rc == A5E.RC_OK, doc
    assert "l=2000u" in (project / "phase3/analog/blk/blk.sp").read_text()


@pytest.mark.parametrize("keepout", [False, True], ids=["exact-bank", "exact-keepout"])
def test_native_fold_preserves_source_device_selection(tmp_path, monkeypatch, keepout):
    import sys
    from types import ModuleType
    import analog_native_route as route

    project = _project(tmp_path, ".subckt blk d g s b\n"
                       "xm1 d g s b xx_lv_nmos w=1u l=0.5u\n"
                       "xr1 d s b rr w=0.5u l=2000u\n.ends blk\n")
    captured, expected = [], []

    def drawn(stage, magicrc, devs, facts, tag="a5probe"):
        cells = {}
        for dev in devs:
            cell = A5E.parse_cell(CHILD_MAG)
            height = (round(dev["pars"]["l"] * 100) + 290
                      if dev["class"] == "resistor" else 3118)
            cell.update(cell=dev["name"], bbox=(0, 0, 254, height))
            cells[A5E.config_key(dev)] = cell
        return 100, cells

    class Builder:
        def __init__(self, *args):
            pass

        def bbox(self, name):
            return SimpleNamespace(width=lambda: 1)

        def device_macro(self, name, members, gap):
            captured.append([member["name"] for member in members])
            raise route.RouteRefused("GROUP_CAPTURED", "stop before geometry/routing")

    pd = tmp_path / "pdk/x/libs.tech/klayout/tech"
    pd.mkdir(parents=True)
    (pd / "layers.map").write_text("")
    tech = tmp_path / "tech.lef"
    tech.write_text("SITE unit\nEND unit\n")
    real_native = A5E._emit_native_routed

    def with_pdk(project, block, blockname, stage, magicrc, facts, args,
                 devs, ports, cells, pin_spec, floorplan, report, bdir, lam, geo, refuse):
        expected.extend(d["name"] for d in devs if d.get("folded_from", d["name"]) == "r1")
        stage.in_container = False
        args.pdk_root = str(tmp_path / "pdk")
        facts.sources.update(tech_lef=str(tech), cell_lef=str(tech))
        return real_native(project, block, blockname, stage, magicrc, facts, args,
                           devs, ports, cells, pin_spec, floorplan, report, bdir, lam,
                           SimpleNamespace(area_lam2={2: 1}, metal_space=lambda *args: 1), refuse)

    package = ModuleType("klayout")
    package.db = ModuleType("klayout.db")
    monkeypatch.setitem(sys.modules, "klayout", package)
    monkeypatch.setitem(sys.modules, "klayout.db", package.db)
    monkeypatch.setattr(A5E, "probe", drawn)
    monkeypatch.setattr(A5E, "join_gates_that_need_it", lambda *args: [])
    monkeypatch.setattr(A5E, "magic_run", lambda *args: None)
    monkeypatch.setattr(A5E, "terminal_map", lambda *args: ({}, None, []))
    monkeypatch.setattr(A5E, "_emit_native_routed", with_pdk)
    monkeypatch.setattr(route, "lef_stack", lambda text: ([], [], {}))
    monkeypatch.setattr(route, "layer_numbers", lambda text: {})
    monkeypatch.setattr(route, "MacroBuilder", Builder)
    banks = ([{"name": "all", "devices": ["*"]}] if keepout else
             [{"name": "bias", "devices": ["r1"]}, {"name": "other", "devices": ["m1"]}])
    plan = {"banks": banks, "keepout": ["r1"] if keepout else [],
            "routing": {"macro_gap_um": 1, "macro_width_um": 10000}}
    rc, result = _run(monkeypatch, project, FakeStage(), "--floorplan", json.dumps(plan))
    assert captured == [expected], result
    assert rc == A5E.RC_REFUSED
    assert result["blocks"]["blk"]["result"] == "GROUP_CAPTURED"


def _gate_join_fixture(monkeypatch, separate, joined):
    facts = A5E.PdkFacts()
    facts.gencells['unit'] = {'namespace': 'pdk', 'params': ['w', 'l', 'm', 'ng', 'conn_gates']}
    devs = [{'model': 'unit', 'pars': {'w': 12.0, 'l': 0.5, 'ng': 2.0}} for _ in range(2)]
    key = A5E.config_key(devs[0])
    cells = {key: {'sections': {'metal2': separate}, 'layers': None}}

    def fake_probe(stage, magicrc, wanted, pdk, tag='a5probe'):
        return 100, {key: {'sections': {'metal2': joined}, 'layers': None}}

    monkeypatch.setattr(A5E, 'probe', fake_probe)
    geo = SimpleNamespace(metal_space=lambda layer, a, b: 21)
    A5E.join_gates_that_need_it(None, '', devs, cells, facts, geo)
    return devs, cells[key]['sections']['metal2']


CLOSE_PADS = [(0, 0, 20, 20), (28, 0, 48, 20)]
ONE_BAR = [(0, 0, 48, 20)]


def test_gates_join_when_that_repairs_their_contacts(monkeypatch):
    devs, drawn = _gate_join_fixture(monkeypatch, CLOSE_PADS, ONE_BAR)
    assert drawn == ONE_BAR and all(dev['join_gates'] for dev in devs)


def test_gates_stay_separate_when_they_already_meet_the_deck(monkeypatch):
    clear = [(0, 0, 20, 20), (41, 0, 61, 20)]
    devs, drawn = _gate_join_fixture(monkeypatch, clear, ONE_BAR)
    assert drawn == clear and not any(dev.get('join_gates') for dev in devs)


def test_diode_ring_uses_declared_port_order():
    child = '''magic
tech pdktech
<< nsubdiffcont >>
rect -80 60 80 80
rect -80 -80 80 -60
rect -80 -60 -60 60
rect 60 -60 80 60
<< pdiffc >>
rect -20 -20 20 20
<< labels >>
rlabel nsubdiffcont 0 -70 0 -70 0 D2
port 1 nsew
rlabel pdiffc 0 0 0 0 0 D1
port 2 nsew
<< end >>
'''
    cell = A5E.parse_cell(child, A5L.layer_identity(MAGIC_TECH))
    mapping, ring, missing = A5E.terminal_map(
        {'class': 'diode', 'nets': ['vss', 'clk']}, cell)
    assert ring == 'nsubdiffcont'
    assert {net: [label['name'] for label in labels]
            for net, labels in mapping.items()} == {'vss': ['D2'], 'clk': ['D1']}
    assert missing == []


def test_diode_incomplete_or_duplicate_ports_remain_unmapped():
    for declarations in ('', 'port 1 nsew\n'):
        text = f'''magic
<< labels >>
rlabel metal1 0 0 0 0 0 A
port 1 nsew
rlabel metal1 10 0 10 0 0 B
{declarations}<< end >>
'''
        mapping, _, missing = A5E.terminal_map(
            {'class': 'diode', 'nets': ['a', 'b']}, A5E.parse_cell(text))
        assert mapping == {}
        assert missing == ['?->a', '?->b']


def test_diode_port_numbers_override_label_file_order():
    text = '''magic
<< labels >>
rlabel metal1 0 0 0 0 0 B
port 2 nsew
rlabel metal1 10 0 10 0 0 A
port 1 nsew
<< end >>
'''
    mapping, _, missing = A5E.terminal_map(
        {'class': 'diode', 'nets': ['a', 'b']}, A5E.parse_cell(text))
    assert {net: labels[0]['name'] for net, labels in mapping.items()} == {
        'a': 'A', 'b': 'B'}
    assert missing == []


def test_repeated_multifinger_mos_maps_both_indices_to_the_same_terminal():
    def contacts(names):
        text = 'magic\n<< labels >>\n' + ''.join(
            f'rlabel metal1 {i} 0 {i} 0 0 {name}\n' for i, name in enumerate(names))
        return A5E.terminal_map(
            {'class': 'mosfet', 'nets': ['out', 'gate', 'supply', 'supply']},
            A5E.parse_cell(text + '<< end >>\n'))

    mapping, _, missing = contacts(
        ['B', 'D0_0', 'G0', 'D0_1', 'S1_0', 'G1', 'S1_1', 'D10_12'])
    assert missing == []
    assert {net: [label['name'] for label in labels]
            for net, labels in mapping.items()} == {
        'out': ['D0_0', 'D0_1', 'D10_12'], 'gate': ['G0', 'G1'],
        'supply': ['S1_0', 'S1_1', 'B']}
    _, _, missing = contacts(['B', 'G0', 'D_0', 'D0_1_2', 'S1_x', 'S0_'])
    assert missing == ['D->out', 'S->supply']
