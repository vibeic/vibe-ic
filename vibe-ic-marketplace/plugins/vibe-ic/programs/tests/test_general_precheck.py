#!/usr/bin/env python3
"""The general tape-out precheck — the route with no operator to refuse it.

WHAT THIS FILE PINS
-------------------
G1  the GDSII reader reports what is IN the stream: database unit, top cells,
    a FLATTENED bounding box with SREF/AREF transforms applied, and exact
    zero-area polygons. Every fixture below is a REAL GDSII byte stream this
    file writes; nothing here is mocked, because a reader tested against a mock
    is a reader tested against our own idea of the format.
G2  THE ORIGIN CHECK DISCRIMINATES, in BOTH directions. The same bytes PASS as
    a HARDMACRO and FAIL as a DIE, and a die drawn at the origin passes while
    one drawn off it fails. A check that cannot fail proves nothing, and one
    that fails on everything proves just as little.
G3  the origin defect is caught in its REAL published shape — geometry pulled
    off the origin not by the top cell's own polygons but by origin-CENTRED
    cells placed at y=0, which is what `u_hawaii_adc`'s streamed `ldo.gds`
    does. Reading only the top cell's own XY records would have reported an
    origin that was fine.
G4  every unanswered declaration question produces NOT_DETERMINED at the check
    that needed it, naming the question — never a pass, and never a default.
G5  a zero-polygon layout is NOT a clean one. The denominator is the only thing
    that tells "0 violations out of 9976" from "0 violations out of 0".
G6  DELEGATION reports the delegate's rc and never re-derives its rule. rc 2 is
    NOT_DETERMINED, not the repo-wide `VACUOUS_PASS`.
G7  the two OPERATOR-SPECIFIC ladder steps are excluded and NAMED, so a reader
    comparing this report against the shuttle one can see the difference is
    deliberate.
G8  the three router files are mutually exclusive, the OPERATOR's answer wins,
    and a tree carrying two at once is REFUSED rather than resolved.
G9  the declaration refuses MALFORMED and passes UNANSWERED — the distinction
    the whole design rests on.
"""
import json
from decimal import Decimal
import struct
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))

import _gds_geometry as GEOM              # noqa: E402
import _tapeout_declaration as TD         # noqa: E402
import _owner_declared as _OD                              # noqa: E402
import general_precheck as GP             # noqa: E402
import tapeout_declaration_gen as TDG     # noqa: E402


def _chosen_plan_project(tmp_path, monkeypatch, answers=None):
    """Independent miniature pre-GDS Floorplan inputs; no EDA invocation."""
    import test_floorplan_core_binding_for_density as FP
    project,pdks,_cfg,_gds,config=FP._fixture(tmp_path)
    volume=pdks/'processA'
    script=volume/'libs.tech/klayout/tech/scripts/sealring.py'
    script.parent.mkdir(parents=True);script.write_text('# synthetic technology facility\n')
    lyp=volume/'libs.tech/klayout/tech/process.lyp'
    lyp.write_text('<layer-properties><properties><source>61/0@1</source></properties></layer-properties>')
    record=project/'reports/phase3/floorplan_rectangles.json'
    plan=json.loads(record.read_text())
    plan['seal_ring_margin']={'applies':True,'deliverable':'DIE','seal_ring_required':True,
        'seal_ring_basis':'the technology ships a die seal-ring generator at '+str(script),
        'pdk_dir':str(volume)}
    record.write_text(json.dumps(plan))
    # The measured layout is encoded only AFTER the independent plan/receipt.
    layout=write_gds(project/'phase3/stage4/gds/generic_top.gds',{
        'generic_top':{'boundaries':[(61,0,_rect(0,0,120000,100000))]}})
    doc,_=TD.merge_answers(TD.blank_declaration(),dict(
        {'deliverable':'DIE','database_unit_um':0.001},**(answers or {})))
    _OD.attest(doc)
    declaration=project/TD.DECLARATION_REL;declaration.write_text(json.dumps(doc))
    (project/'phase3/librelane_switch.json').write_text(json.dumps({
        'steps':{s:'direct' for s in ['26','31','34','37']}}))
    finishing=project/'reports/phase3/die_finishing.json'
    finishing.write_text(json.dumps({'producer':'die_finishing_gen',
        'seal_ring':{'state':'PASS'},'die_id':{'state':'NOT_APPLICABLE','reason':'synthetic non-CoB route'}}))
    (project/'phase3/stage3/pnr/die_finished.def').write_text('synthetic finished DEF fixture\n')
    monkeypatch.setattr(GP._pdkauth,'resolve_volume',lambda *a,**k:(volume,'synthetic selected technology',[]))
    def run(cmd,timeout):
        if Path(cmd[1]).name=='die_finishing_check.py':
            import subprocess
            cp=subprocess.run(cmd,capture_output=True,text=True)
            return cp.returncode,cp.stdout,cp.stderr
        return 0,'synthetic unrelated delegate transport; no physical measurement',''
    monkeypatch.setattr(GP,'default_runner',run)
    return project,layout,config,record,finishing


def _chosen_plan_cli(project,layout):
    out=project/'chosen-plan-precheck.json'
    before=(project/TD.DECLARATION_REL).read_bytes()
    rc=GP.main([str(project),'--gds',str(layout),'--pdk','processA','--json',str(out)])
    report=json.loads(out.read_text())
    assert (project/TD.DECLARATION_REL).read_bytes()==before
    return rc,{row['step_id']:row for row in report['steps']}


def test_same_bound_plan_survives_absolute_producer_then_cwd_gate(tmp_path,monkeypatch):
    p,gds,_cfg,plan,_finish=_chosen_plan_project(tmp_path,monkeypatch)
    relevant=('KLayout.CheckTopLevel','KLayout.CheckSize','General.SealRing')
    absolute_rc,absolute_rows=_chosen_plan_cli(p,gds)
    assert absolute_rc==0
    assert all(absolute_rows[sid]['verdict']==GP.PASS for sid in relevant)
    monkeypatch.chdir(p)
    relative_rc,relative_rows=_chosen_plan_cli(Path('.'),gds)
    assert relative_rc==0, 'same bound Floorplan intent was lost by the canonical cwd project representation'
    assert all(relative_rows[sid]['verdict']==GP.PASS for sid in relevant)
    for sid in relevant:
        assert relative_rows[sid]['measured']['expected_source']==absolute_rows[sid]['measured']['expected_source']
    receipt=p/'phase3/librelane/15-floorplan/02-openroad-floorplan/vibeic_receipt.json'
    for fault,path in [('receipt',receipt),('geometry',plan)]:
        before=path.read_bytes()
        data=json.loads(before)
        if fault=='receipt':data['sha256']['config.json']='0'*64
        else:data['die_rect_um'][2]+=1
        path.write_text(json.dumps(data))
        try:
            rc,rows=_chosen_plan_cli(Path('.'),gds)
            assert rc==1 and all(rows[sid]['verdict']==GP.NOT_DETERMINED for sid in relevant),fault
            print('RELATIVE_PLAN_MUTATION_REFUSED',fault)
        finally:
            path.write_bytes(before)


def test_chosen_pre_gds_plan_answers_only_unanswered_physical_expectations(tmp_path,monkeypatch):
    p,gds,_cfg,_plan,_finish=_chosen_plan_project(tmp_path,monkeypatch)
    rc,rows=_chosen_plan_cli(p,gds)
    assert rc==0, 'bound pre-GDS producer intent was not consumed by the normal general-precheck CLI'
    for sid in ['KLayout.CheckTopLevel','KLayout.CheckSize','General.SealRing']:
        assert rows[sid]['verdict']==GP.PASS,sid
        assert 'floorplan' in rows[sid]['measured']['expected_source'].lower()
    assert rows['KLayout.CheckTopLevel']['measured']['declared_top_cell']==TD.NOT_DETERMINED
    assert rows['KLayout.CheckSize']['measured']['declared_origin_um']==TD.NOT_DETERMINED
    assert rows['General.SealRing']['measured']['seal_ring_required_declared']==TD.NOT_DETERMINED


def test_chosen_plan_never_corrects_explicit_or_measured_geometry_conflicts(tmp_path,monkeypatch):
    for fault in ['top','origin','size','explicit-top','explicit-origin','explicit-size']:
        answers={'top_cell':'wrong_top'} if fault=='explicit-top' else (
            {'die_origin_um':[5,7]} if fault=='explicit-origin' else (
            {'die_area_um':[0,0,90,80]} if fault=='explicit-size' else {}))
        p,gds,_cfg,_plan,_finish=_chosen_plan_project(tmp_path/fault,monkeypatch,answers)
        if fault in ['top','origin','size']:
            name='wrong_top' if fault=='top' else 'generic_top'
            box=_rect(3000,4000,123000,104000) if fault=='origin' else (
                _rect(0,0,90000,80000) if fault=='size' else _rect(0,0,120000,100000))
            write_gds(gds,{name:{'boundaries':[(61,0,box)]}})
        rc,rows=_chosen_plan_cli(p,gds)
        sid='KLayout.CheckTopLevel' if 'top' in fault else 'KLayout.CheckSize'
        assert rc==1 and rows[sid]['verdict']==GP.FAIL, 'independent expected geometry failed to refuse '+fault
        print('CHOSEN_PLAN_CONFLICT',fault,rows[sid]['verdict'])


def test_unbound_or_malformed_plan_cannot_answer_the_declaration(tmp_path,monkeypatch):
    for fault in ['missing-receipt','changed-receipt','stale-config','wrong-top-config',
                  'missing-plan','wrong-program','malformed-declaration','no-seal-intent']:
        p,gds,cfg,plan,_finish=_chosen_plan_project(tmp_path/fault,monkeypatch)
        receipt=p/'phase3/librelane/15-floorplan/02-openroad-floorplan/vibeic_receipt.json'
        if fault=='missing-receipt':receipt.unlink()
        elif fault=='changed-receipt':
            d=json.loads(receipt.read_text());d['sha256']['config.json']='0'*64;receipt.write_text(json.dumps(d))
        elif fault in ['stale-config','wrong-top-config']:
            d=json.loads(cfg.read_text());d['DIE_AREA']=[0,0,90,80] if fault=='stale-config' else d['DIE_AREA']
            if fault=='wrong-top-config':d['DESIGN_NAME']='different'
            cfg.write_text(json.dumps(d))
        elif fault=='missing-plan':plan.unlink()
        elif fault=='wrong-program':
            d=json.loads(plan.read_text());d['program']='unrelated';plan.write_text(json.dumps(d))
        elif fault=='no-seal-intent':
            d=json.loads(plan.read_text());d['seal_ring_margin']['seal_ring_required']=False;plan.write_text(json.dumps(d))
        else:
            d=json.loads((p/TD.DECLARATION_REL).read_text());d['answers'].pop('die_origin_um')
            (p/TD.DECLARATION_REL).write_text(json.dumps(d))
        rc,rows=_chosen_plan_cli(p,gds)
        sid='General.SealRing' if fault=='no-seal-intent' else 'KLayout.CheckTopLevel'
        assert rc==1 and rows[sid]['verdict']==GP.NOT_DETERMINED,fault
        print('CHOSEN_PLAN_UNBOUND',fault,rows[sid]['verdict'])


def test_chosen_seal_requirement_still_reads_and_refuses_the_real_finishing_report(tmp_path,monkeypatch):
    for fault in ['missing-report','missing-finished-def','seal-fail']:
        p,gds,_cfg,_plan,finish=_chosen_plan_project(tmp_path/fault,monkeypatch)
        if fault=='missing-report':finish.unlink()
        elif fault=='missing-finished-def':(p/'phase3/stage3/pnr/die_finished.def').unlink()
        else:
            d=json.loads(finish.read_text());d['seal_ring']['state']='FAIL';finish.write_text(json.dumps(d))
        rc,rows=_chosen_plan_cli(p,gds)
        assert rc==1 and rows['General.SealRing']['verdict']!=GP.PASS,fault
        print('CHOSEN_PLAN_SEAL_NEGATIVE',fault,rows['General.SealRing']['verdict'])


# --------------------------------------------------------------------------- #
# A minimal GDSII WRITER, so every fixture is a real stream.
#
# The reader under test must not be fed a dict that we also built. It is fed
# bytes in the format, produced by an independent encoder written from the
# record layout — which is the only way a round-trip proves anything about the
# decoder.
# --------------------------------------------------------------------------- #
def _rec(rtype: int, dtype: int, payload: bytes = b"") -> bytes:
    if len(payload) % 2:
        payload += b"\x00"
    return struct.pack(">HBB", len(payload) + 4, rtype, dtype) + payload


def _real8(value: float) -> bytes:
    """GDSII excess-64 base-16 real. Written, not copied from the reader."""
    if value == 0:
        return b"\x00" * 8
    sign = 0x80 if value < 0 else 0x00
    value = abs(value)
    exponent = 0
    while value >= 1.0:
        value /= 16.0
        exponent += 1
    while value < 1.0 / 16.0:
        value *= 16.0
        exponent -= 1
    mantissa = int(round(value * (1 << 56)))
    if mantissa >= (1 << 56):                       # rounded up past the top
        mantissa >>= 4
        exponent += 1
    return bytes([sign | (exponent + 64)]) + mantissa.to_bytes(7, "big")


def _ascii(text: str) -> bytes:
    raw = text.encode("ascii")
    return raw + (b"\x00" if len(raw) % 2 else b"")


def _xy(points) -> bytes:
    flat = []
    for x, y in points:
        flat += [int(x), int(y)]
    return struct.pack(f">{len(flat)}i", *flat)


def write_gds(path: Path, cells, dbu_meters: float = 1e-9,
              user_per_dbu: float = 1e-3) -> Path:
    """`cells` = {name: {"boundaries": [(layer, dt, [(x,y), ...])],
                         "srefs": [(name, x, y)]}} in database units."""
    out = bytearray()
    out += _rec(0x00, 0x02, struct.pack(">h", 600))              # HEADER
    out += _rec(0x01, 0x02, struct.pack(">12h", *([0] * 12)))    # BGNLIB
    out += _rec(0x02, 0x06, _ascii("TESTLIB"))                   # LIBNAME
    out += _rec(0x03, 0x05, _real8(user_per_dbu) + _real8(dbu_meters))
    for name, body in cells.items():
        out += _rec(0x05, 0x02, struct.pack(">12h", *([0] * 12)))  # BGNSTR
        out += _rec(0x06, 0x06, _ascii(name))                     # STRNAME
        for layer, dtype, pts in body.get("boundaries", ()):
            out += _rec(0x08, 0x00)                               # BOUNDARY
            out += _rec(0x0D, 0x02, struct.pack(">h", layer))     # LAYER
            out += _rec(0x0E, 0x02, struct.pack(">h", dtype))     # DATATYPE
            out += _rec(0x10, 0x03, _xy(pts))                     # XY
            out += _rec(0x11, 0x00)                               # ENDEL
        for sname, x, y in body.get("srefs", ()):
            out += _rec(0x0A, 0x00)                               # SREF
            out += _rec(0x12, 0x06, _ascii(sname))                # SNAME
            out += _rec(0x10, 0x03, _xy([(x, y)]))                # XY
            out += _rec(0x11, 0x00)                               # ENDEL
        out += _rec(0x07, 0x00)                                   # ENDSTR
    out += _rec(0x04, 0x00)                                       # ENDLIB
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


def _rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def _die_at_origin(path: Path, w=100_000, h=80_000) -> Path:
    """A well-formed die: one top cell, lower-left exactly at (0,0)."""
    return write_gds(path, {"chip_top": {
        "boundaries": [(67, 20, _rect(0, 0, w, h))]}})


def _die_off_origin_via_children(path: Path) -> Path:
    """G3 — the REAL published shape of the defect.

    The top cell's own geometry sits in the first quadrant. The negative extent
    comes entirely from a child cell that is ORIGIN-CENTRED by its generator's
    convention and is placed at y=0 — exactly what `u_hawaii_adc`'s streamed
    `ldo.gds` does, where a 446.61 um resistor centred on its own origin drags
    the flattened box to y = -223.305 um.

    A reader that looked only at the top cell's own XY records would report a
    lower-left of (0, 0) here and see nothing wrong.
    """
    return write_gds(path, {
        "dev_centred": {"boundaries": [(67, 20, _rect(-1480, -223_305,
                                                      1480, 223_305))]},
        "chip_top": {
            "boundaries": [(67, 20, _rect(0, 0, 100_000, 80_000))],
            "srefs": [("dev_centred", 307_975, 0)]},
    })


# --------------------------------------------------------------------------- #
# G1 — the reader reports what is in the stream
# --------------------------------------------------------------------------- #
def test_g1_reader_reports_units_tops_and_bbox(tmp_path):
    gds = _die_at_origin(tmp_path / "chip_top.gds")
    lay = GEOM.read_layout(gds)
    assert lay.dbu_um == pytest.approx(0.001)
    assert lay.top_cells() == ["chip_top"]
    doc = GEOM.summarise(lay)
    assert doc["bbox_dbu"] == [0, 0, 100_000, 80_000]
    assert doc["bbox_um"] == pytest.approx([0.0, 0.0, 100.0, 80.0])
    assert doc["width_um"] == pytest.approx(100.0)
    assert doc["polygon_count"] == 1
    assert doc["zero_area_polygon_count"] == 0


def test_g1_reader_refuses_a_file_that_is_not_gdsii(tmp_path):
    bad = tmp_path / "not.gds"
    bad.write_bytes(b"this is not a GDSII stream at all, not even close")
    with pytest.raises(GEOM.GdsError):
        GEOM.read_layout(bad)


def test_g1_reader_refuses_oasis_rather_than_half_parsing_it(tmp_path):
    oas = tmp_path / "chip.oas"
    oas.write_bytes(b"%SEMI-OASIS\r\n")
    with pytest.raises(GEOM.GdsError) as exc:
        GEOM.read_layout(oas)
    # An empty, clean-looking result from a half-parsed container is the exact
    # failure this refusal exists to prevent, so the reason has to say so.
    assert "OASIS" in str(exc.value)


def test_g1_bbox_resolves_a_reference_and_is_not_the_top_cells_own_extent(tmp_path):
    gds = _die_off_origin_via_children(tmp_path / "chip_top.gds")
    lay = GEOM.read_layout(gds)
    own = [p for e in lay.cells["chip_top"].own_area_elements() for p in e.xy]
    assert min(y for _x, y in own) == 0            # the top cell alone is fine
    doc = GEOM.summarise(lay)
    assert doc["bbox_dbu"][1] == pytest.approx(-223_305)   # the child is not


def test_g1_a_reference_cycle_is_a_datum_not_a_crash(tmp_path):
    gds = write_gds(tmp_path / "loop.gds", {
        "a": {"boundaries": [(67, 20, _rect(0, 0, 10, 10))],
              "srefs": [("b", 0, 0)]},
        "b": {"srefs": [("a", 0, 0)]},
    })
    lay = GEOM.read_layout(gds)
    res = GEOM.flattened_bbox(lay, "a")
    assert res.cycles, "a self-referential hierarchy must be REPORTED"
    assert res.complete is False


# --------------------------------------------------------------------------- #
# G2 / G3 — THE ORIGIN CHECK, in both directions
# --------------------------------------------------------------------------- #
def _project(tmp_path: Path, gds_maker, answers: dict) -> Path:
    proj = tmp_path / "proj"
    gds_maker(proj / "phase3" / "stage4" / "gds" / "chip_top.gds")
    doc, ignored = TD.merge_answers(TD.blank_declaration(), answers)
    _OD.attest(doc)   # a fixture that answers `deliverable` declared it
    assert not ignored, f"test wrote an unknown answer key: {ignored}"
    p = proj / TD.DECLARATION_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=2))
    return proj


def _step(rep, step_id):
    return next(s for s in rep.steps if s.step_id == step_id)


_NEVER_RAN = lambda cmd, timeout: (2, "", "no tool here")   # noqa: E731


def test_g2_a_die_drawn_at_the_origin_passes_checksize(tmp_path):
    proj = _project(tmp_path, _die_at_origin, {
        "deliverable": "DIE", "top_cell": "chip_top",
        "die_origin_um": [0, 0], "die_area_um": [0, 0, 100.0, 80.0],
        "database_unit_um": 0.001})
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    assert _step(rep, "KLayout.CheckSize").verdict == GP.PASS


def test_g2_the_same_die_drawn_off_the_origin_fails_checksize(tmp_path):
    proj = _project(tmp_path, _die_off_origin_via_children, {
        "deliverable": "DIE", "top_cell": "chip_top",
        "die_origin_um": [0, 0], "database_unit_um": 0.001})
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    ev = _step(rep, "KLayout.CheckSize")
    assert ev.verdict == GP.FAIL
    assert "-223.305" in ev.evidence
    assert rep.verdict == GP.FAIL


def test_g2_the_same_bytes_pass_as_a_hardmacro_and_fail_as_a_die(tmp_path):
    """The one comparison that shows the check is not a filter on the file.

    This is the published `u_hawaii_adc` case in miniature: the streamed
    `ldo.gds` is byte-identical to the analog hardmacro's own GDS, and its LEF
    DECLARES the offset (`ORIGIN 4.500 223.305 ; SIZE 332.580 BY 463.415`),
    matching the measured box to the micron. Legal for a macro. Not legal for a
    die. What differs is the DECLARATION, and so is the verdict.
    """
    as_die = _project(tmp_path / "d", _die_off_origin_via_children, {
        "deliverable": "DIE", "top_cell": "chip_top",
        "die_origin_um": [0, 0], "database_unit_um": 0.001})
    as_macro = _project(tmp_path / "m", _die_off_origin_via_children, {
        "deliverable": "HARDMACRO", "top_cell": "chip_top",
        "database_unit_um": 0.001})
    die_gds = (as_die / "phase3/stage4/gds/chip_top.gds").read_bytes()
    macro_gds = (as_macro / "phase3/stage4/gds/chip_top.gds").read_bytes()
    assert die_gds == macro_gds, "the two fixtures must be the same bytes"

    assert _step(GP.evaluate(as_die, runner=_NEVER_RAN),
                 "KLayout.CheckSize").verdict == GP.FAIL
    assert _step(GP.evaluate(as_macro, runner=_NEVER_RAN),
                 "KLayout.CheckSize").verdict == GP.PASS


def test_g2_a_declared_die_size_that_does_not_match_is_refused(tmp_path):
    proj = _project(tmp_path, _die_at_origin, {
        "deliverable": "DIE", "top_cell": "chip_top",
        "die_origin_um": [0, 0], "die_area_um": [0, 0, 999.0, 999.0],
        "database_unit_um": 0.001})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "KLayout.CheckSize")
    assert ev.verdict == GP.FAIL
    assert "999" in ev.evidence


def test_g2_the_top_cell_name_is_compared_against_the_declaration(tmp_path):
    proj = _project(tmp_path, _die_at_origin, {
        "deliverable": "DIE", "top_cell": "some_other_name",
        "die_origin_um": [0, 0], "database_unit_um": 0.001})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "KLayout.CheckTopLevel")
    assert ev.verdict == GP.FAIL
    assert "some_other_name" in ev.evidence


def test_g2_two_top_level_cells_are_refused(tmp_path):
    proj = tmp_path / "proj"
    write_gds(proj / "phase3/stage4/gds/chip_top.gds", {
        "chip_top": {"boundaries": [(67, 20, _rect(0, 0, 100, 100))]},
        "orphan": {"boundaries": [(67, 20, _rect(0, 0, 10, 10))]},
    })
    doc, _ = TD.merge_answers(TD.blank_declaration(),
                              {"deliverable": "DIE", "top_cell": "chip_top"})
    _OD.attest(doc)
    p = proj / TD.DECLARATION_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc))
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "KLayout.CheckTopLevel")
    assert ev.verdict == GP.FAIL
    assert "2 top-level cell" in ev.evidence


# --------------------------------------------------------------------------- #
# G4 — an unanswered question is NOT_DETERMINED at the check that needed it
# --------------------------------------------------------------------------- #
def test_g4_no_declaration_at_all_is_not_determined_never_a_pass(tmp_path):
    proj = tmp_path / "proj"
    _die_at_origin(proj / "phase3/stage4/gds/chip_top.gds")
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    assert rep.verdict == GP.NOT_DETERMINED
    assert _step(rep, "KLayout.CheckSize").verdict == GP.NOT_DETERMINED
    assert rep.declaration_present is False
    # It must name WHICH answer it went without, not just that it went without.
    assert "deliverable" in _step(rep, "KLayout.CheckSize").evidence


def test_g4_an_undeclared_deliverable_concludes_nothing_about_the_origin(tmp_path):
    proj = _project(tmp_path, _die_off_origin_via_children,
                    {"top_cell": "chip_top", "database_unit_um": 0.001})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "KLayout.CheckSize")
    assert ev.verdict == GP.NOT_DETERMINED
    assert "HARDMACRO" in ev.evidence and "DIE" in ev.evidence


def test_g4_a_wrong_database_unit_is_a_refusal(tmp_path):
    proj = _project(tmp_path, _die_at_origin, {
        "deliverable": "DIE", "top_cell": "chip_top",
        "die_origin_um": [0, 0], "database_unit_um": 0.005})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "General.DatabaseUnit")
    assert ev.verdict == GP.FAIL
    assert "wrong grid" in ev.evidence


def test_g4_forbidden_layers_needs_a_declaration_and_then_bites(tmp_path):
    silent = _project(tmp_path / "a", _die_at_origin,
                      {"deliverable": "DIE", "top_cell": "chip_top"})
    ev = _step(GP.evaluate(silent, runner=_NEVER_RAN),
               "General.ForbiddenLayers")
    assert ev.verdict == GP.NOT_DETERMINED

    banned = _project(tmp_path / "b", _die_at_origin,
                      {"deliverable": "DIE", "top_cell": "chip_top",
                       "forbidden_layers": ["67/20"]})
    ev = _step(GP.evaluate(banned, runner=_NEVER_RAN),
               "General.ForbiddenLayers")
    assert ev.verdict == GP.FAIL and "67/20" in ev.evidence


# --------------------------------------------------------------------------- #
# G5 — the denominator
# --------------------------------------------------------------------------- #
def test_g5_zero_violations_over_zero_polygons_is_not_a_pass(tmp_path):
    proj = tmp_path / "proj"
    write_gds(proj / "phase3/stage4/gds/chip_top.gds", {"chip_top": {}})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN),
               "Checker.KLayoutZeroAreaPolygons")
    assert ev.verdict == GP.NOT_DETERMINED
    assert "0 polygons" in ev.evidence


def test_g5_a_degenerate_polygon_is_found_exactly(tmp_path):
    proj = tmp_path / "proj"
    write_gds(proj / "phase3/stage4/gds/chip_top.gds", {"chip_top": {
        "boundaries": [
            (67, 20, _rect(0, 0, 100, 100)),          # real
            (67, 20, [(0, 0), (50, 0), (100, 0), (0, 0)]),   # collinear
        ]}})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN),
               "Checker.KLayoutZeroAreaPolygons")
    assert ev.verdict == GP.FAIL
    assert ev.measured["zero_area_polygon_count"] == 1
    assert ev.measured["polygon_count"] == 2       # the denominator is stated


def test_g5_the_summary_line_always_states_the_denominator(tmp_path):
    proj = _project(tmp_path, _die_at_origin,
                    {"deliverable": "DIE", "top_cell": "chip_top"})
    line = GP.evaluate(proj, runner=_NEVER_RAN).summary_line()
    for token in ("layouts_found=", "ladder_steps_required=",
                  "steps_with_evidence=", "declaration_answered="):
        assert token in line


def test_g5_a_project_with_no_layout_refuses_over_the_empty_set(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    assert rep.verdict == GP.NOT_DETERMINED
    assert rep.layouts_found == 0
    assert len(rep.undetermined_steps) == len(GP.LADDER)


# --------------------------------------------------------------------------- #
# G6 — delegation reports the delegate's rc, and never re-derives its rule
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rc,expected", [
    (0, GP.PASS),
    (1, GP.FAIL),
    (2, GP.NOT_DETERMINED),      # NOT the repo-wide VACUOUS_PASS
    (124, GP.NOT_DETERMINED),
])
def test_g6_delegated_rc_maps_to_the_verdict(tmp_path, rc, expected):
    proj = _project(tmp_path, _die_at_origin,
                    {"deliverable": "DIE", "top_cell": "chip_top"})
    rep = GP.evaluate(proj, runner=lambda cmd, t: (rc, "out", "err"))
    assert _step(rep, "Checker.MagicDRC").verdict == expected


def test_g6_no_rule_deck_literal_lives_in_this_program():
    """The delegated half must contain no rule of its own.

    A density window, an antenna ratio or a DRC spacing copied in here would be
    OURS — editable, and able to drift into passing — which is the exact
    property that makes the operator's container stronger than anything we
    write. So the source is checked for the shape of such a constant.
    """
    text = (PROGRAMS / "general_precheck.py").read_text()
    for banned in ("min_density", "max_density", "antenna_ratio",
                   "MIN_DENSITY", "MAX_DENSITY", "spacing_um"):
        assert banned not in text, f"a PDK rule leaked into the assembly: {banned}"


def test_g6_a_missing_delegate_is_not_determined_not_a_pass(tmp_path):
    proj = _project(tmp_path, _die_at_origin,
                    {"deliverable": "DIE", "top_cell": "chip_top"})
    rep = GP.evaluate(proj, runner=_NEVER_RAN, programs_dir=tmp_path / "empty")
    ev = _step(rep, "Checker.KLayoutDRC")
    assert ev.verdict == GP.NOT_DETERMINED
    assert "does not exist" in ev.evidence


def test_g6_a_seal_ring_declared_away_is_not_checked_and_says_so(tmp_path):
    proj = _project(tmp_path, _die_at_origin,
                    {"deliverable": "DIE", "top_cell": "chip_top",
                     "seal_ring_required": False})
    ev = _step(GP.evaluate(proj, runner=_NEVER_RAN), "General.SealRing")
    assert ev.verdict == GP.NOT_DETERMINED
    assert "not the same as checked-and-clean" in ev.evidence


# --------------------------------------------------------------------------- #
# G7 — the operator-specific steps are excluded and NAMED
# --------------------------------------------------------------------------- #
def test_g7_the_two_operator_specific_steps_are_out_and_named(tmp_path):
    proj = _project(tmp_path, _die_at_origin,
                    {"deliverable": "DIE", "top_cell": "chip_top"})
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    ids = {s.step_id for s in rep.steps}
    assert "KLayout.CheckPadMask" not in ids
    assert "KLayout.GenerateID" not in ids
    excluded = {e["step_id"] for e in rep.operator_specific_excluded}
    assert excluded == {"KLayout.CheckPadMask", "KLayout.GenerateID"}
    for e in rep.operator_specific_excluded:
        assert len(e["reason"]) > 60, "a silent exclusion is the defect"


def test_g7_this_route_does_not_weaken_the_shuttle_route():
    """37.5ic's verdict must stay the one we did not write.

    The general precheck must not be reachable from a project that has an
    operator template: `route_of` gives the OPERATOR's answer priority over
    anything the design declares about itself.
    """
    doc, _ = TD.merge_answers(TD.blank_declaration(), {"deliverable": "DIE"})
    _OD.attest(doc)
    assert TD.route_of(doc, has_slots=True) == TD.ROUTE_SHUTTLE
    assert TD.route_of(doc, has_slots=False) == TD.ROUTE_SELF_TAPEOUT


# --------------------------------------------------------------------------- #
# G8 — the three routes
# --------------------------------------------------------------------------- #








def test_g8_a_die_retires_only_a_marker_this_flow_itself_wrote(tmp_path):
    import _submission_template as ST
    proj = tmp_path / "proj"
    (proj / "input/submission_template").mkdir(parents=True)
    (proj / ST.NO_TEMPLATE_REL).write_text(ST.NO_TEMPLATE_MARKER + "\nstale\n")
    ans = proj / "answers.json"
    ans.write_text(json.dumps({"deliverable": "DIE",
                               TD.PROVENANCE_KEY: _OD.provenance()}))
    TDG.main([str(proj), "--answers", str(ans)])
    assert not (proj / ST.NO_TEMPLATE_REL).exists()   # ours, retired

    (proj / ST.NO_TEMPLATE_REL).write_text("# somebody else\n")
    TDG.main([str(proj), "--answers", str(ans)])
    assert (proj / ST.NO_TEMPLATE_REL).is_file()      # theirs, untouched


# --------------------------------------------------------------------------- #
# G9 — the declaration: 21 questions, malformed refused, unanswered passed
#
# 18 -> 20 with `macro_area_um` / `macro_origin_um` (vibe-ic#2118): a HARDMACRO
# states its own bounding box under a name that says so, because the `die_*`
# pair it used to be handed is `required_for=(DIE,)` and a macro owes no answer
# about a die. Registered here BY NAME below, not just by count.
# --------------------------------------------------------------------------- #
def test_g9_there_are_exactly_twenty_one_questions_in_three_sections():
    assert len(TD.QUESTIONS) == 21
    assert TD.SECTION_COUNTS == {"2A_die_size": 9, "2B_pad_ring": 8,
                                 "2C_seal_ring": 4}
    audit = TD.audit(TD.blank_declaration())
    assert audit["questions_total"] == 21
    assert audit["answered"] == 0 and audit["unanswered"] == 21
    assert {"macro_area_um", "macro_origin_um"} <= {q.key for q in TD.QUESTIONS}


def test_g9_a_blank_declaration_holds_no_value_that_is_not_the_sentinel():
    """The one property a default could hide behind. Checked exhaustively."""
    doc = TD.blank_declaration()
    for key, value in doc["answers"].items():
        assert value == TD.NOT_DETERMINED, f"{key} was defaulted to {value!r}"
    assert doc[TD.FORBIDDEN_LAYERS_KEY] == TD.NOT_DETERMINED
    assert TD.validate(doc) == [], "a blank declaration is not malformed"


def test_g9_the_sentinel_cannot_be_used_to_answer_a_question():
    doc, _ = TD.merge_answers(TD.blank_declaration(),
                              {"top_cell": TD.NOT_DETERMINED})
    assert TD.answer(doc, "top_cell") == TD.NOT_DETERMINED
    assert TD.audit(doc)["answered"] == 0


@pytest.mark.parametrize("answers,rule", [
    ({"deliverable": "CHIP"}, TD.RULE_ENUM_INVALID),
    ({"die_area_um": [0, 0, 10]}, TD.RULE_RECT_INVALID),
    ({"die_area_um": [10, 10, 10, 20]}, TD.RULE_RECT_INVALID),   # degenerate
    ({"die_origin_um": [0]}, TD.RULE_POINT_INVALID),
    ({"database_unit_um": 0}, TD.RULE_NUMBER_INVALID),
    ({"database_unit_um": -1}, TD.RULE_NUMBER_INVALID),
])
def test_g9_malformed_answers_are_refused(answers, rule):
    doc = TD.blank_declaration()
    doc["answers"].update(answers)          # bypass merge: this IS the mutation
    assert rule in [r["rule"] for r in TD.validate(doc)]


def test_g9_a_question_that_is_absent_is_malformed_not_unanswered():
    doc = TD.blank_declaration()
    del doc["answers"]["die_area_um"]
    rules = [r["rule"] for r in TD.validate(doc)]
    assert TD.RULE_FIELD_MISSING in rules


def test_g9_an_unknown_answer_key_is_never_written_through():
    doc, ignored = TD.merge_answers(TD.blank_declaration(),
                                    {"die_are_um": [0, 0, 1, 1]})
    assert ignored == ["die_are_um"]
    assert "die_are_um" not in doc["answers"]
    assert TD.answer(doc, "die_area_um") == TD.NOT_DETERMINED


def test_g9_every_question_names_a_consumer_that_exists():
    """A question nobody reads is carried forever because it once seemed sensible."""
    for q in TD.QUESTIONS:
        assert (PROGRAMS / f"{q.consumer}.py").is_file(), \
            f"{q.key} names consumer {q.consumer!r}, which does not exist"


def test_g9_a_hardmacro_owes_fewer_answers_and_the_report_says_which():
    doc, _ = TD.merge_answers(TD.blank_declaration(),
                              {"deliverable": "HARDMACRO"})
    _OD.attest(doc)   # only a DECLARED hardmacro owes fewer answers
    audit = TD.audit(doc)
    assert audit["not_applicable"] > 0
    na = audit["sections"]["2B_pad_ring"]["not_applicable_keys"]
    assert len(na) == 8, "an IP has no pad ring, and that is stated not implied"


def test_g9_a_malformed_declaration_leaves_every_declared_step_undetermined(tmp_path):
    proj = tmp_path / "proj"
    _die_at_origin(proj / "phase3/stage4/gds/chip_top.gds")
    p = proj / TD.DECLARATION_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"schema": "vibe-ic/tapeout_declaration/1", "answers": {}}')
    rep = GP.evaluate(proj, runner=_NEVER_RAN)
    assert rep.declaration_refusals, "a declaration with no questions is malformed"
    # Half-reading it would be worse than not reading it.
    assert _step(rep, "KLayout.CheckSize").verdict == GP.NOT_DETERMINED


# --------------------------------------------------------------------------- #
# G10 — THIS LADDER DOES NOT WRITE OVER THE FLOW'S OWN ARTEFACTS
#
# Every DELEGATED step re-RUNS an in-tree checker and gives it a `--json`
# target. Until `DELEGATE_REPORT_DIR` existed those targets WERE the flow's
# canonical report paths, so a precheck run replaced four sign-off artefacts it
# does not own with the output of a weaker invocation — MEASURED on
# `reports/phase3/drc_signoff.json`, where step 31 passes `--signoff --under
# reports/phase3/drc_signoff.rpt` and this ladder passes neither, and the two
# JSONs differ (811 B with `summary.scoped_under` vs 308 B without it).
# `signoff_ladder_run.check_tier_1_drc` grades release-gating tier T1 off that
# file.
#
# Asserted against the LIVE yaml rather than a remembered list, and against
# BASENAMES as well as full paths, because discovery in this tree is by
# recursive glob (`reports/**/drc_signoff.json`) — a private directory keeping
# the canonical NAME would still be found and still be graded as the sign-off.
# --------------------------------------------------------------------------- #
FLOW_YAML = PROGRAMS.parent / "flow" / "phase1_phase2_phase3.yaml"


def _flow_owned_report_paths():
    """Every report path the flow DECLARES or a gate DESIGNATES, from the yaml.

    Deliberately over-broad on the gate side: any `--json`/`--out`/`--output`/
    `--report` token in any gate command. A false member here costs a delegate
    one rename; a missing one costs a silently overwritten sign-off.
    """
    import re
    import yaml
    doc = yaml.safe_load(FLOW_YAML.read_text(encoding="utf-8"))
    paths = set()
    flag = re.compile(r"--(?:json|out|output|report)\s+(\S+)")
    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "required_outputs" and isinstance(v, list):
                    paths.update(str(x) for x in v if isinstance(x, str))
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            paths.update(flag.findall(node))
    walk(doc)
    return {p for p in paths if p.endswith((".json", ".rpt", ".log", ".txt"))}


def test_g10_no_delegate_writes_over_a_flow_owned_report():
    owned = _flow_owned_report_paths()
    assert owned, "the flow yaml yielded no report path at all — this guard " \
                  "cannot see its subject, which is not the same as a clean run"
    owned_names = {Path(p).name for p in owned}
    for step in GP.LADDER:
        if step.delegate is None:
            continue
        rel = step.delegate.report_rel
        assert rel not in owned, (
            f"{step.step_id} writes {rel!r}, which the flow declares or "
            f"designates. Re-running a checker into the flow's own path "
            f"replaces that step's verdict with this ladder's weaker one.")
        assert Path(rel).name not in owned_names, (
            f"{step.step_id} writes basename {Path(rel).name!r}, which a "
            f"flow-owned report also uses. Discovery here is by recursive "
            f"glob, so a private directory does not save it.")
        assert rel.startswith(GP.DELEGATE_REPORT_DIR + "/"), (
            f"{step.step_id} writes {rel!r}, outside this ladder's own "
            f"{GP.DELEGATE_REPORT_DIR!r}")


def test_g10_the_guard_sees_the_collision_it_was_written_for():
    """NEGATIVE CONTROL. The exact path this ladder used to write must still be
    recognised as flow-owned — otherwise the guard above is asserting over an
    empty set and would pass on the very defect it was written for."""
    owned = _flow_owned_report_paths()
    assert "reports/phase3/drc_signoff.json" in owned
    for p in ("reports/phase3/die_finishing.json",
              "reports/phase3/antenna_signoff.json",
              "reports/phase3/drc_router.json"):
        assert p in owned, p


# ── #2061 R-04 — a delegate's published evidence is whole lines, never a byte
# tail. Measured on the tree that ships: the 400-char TAIL began mid-token at a
# point set by the LENGTH OF THE PROJECT PATH, so the same refusal published
# different evidence text from two directories.
def _gp_module():
    import importlib.util as ilu
    prog = Path(__file__).resolve().parent.parent / "general_precheck.py"
    spec = ilu.spec_from_file_location("_gp_ev", str(prog))
    mod = ilu.module_from_spec(spec)
    sys.modules["_gp_ev"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_evidence_tail_is_the_same_text_from_two_project_paths():
    mod = _gp_module()
    body = ("refusing: the rule deck is absent\n"
            "checked 3 candidate decks\n")

    def published(path_len):
        proj = "/" + "d" * path_len + "/proj"
        return mod._evidence_tail(f"reading {proj}/layout.gds\n" + body)

    short, long = published(420), published(900)
    # Both inputs are longer than the 400-char budget. BYTE-COUNTED the pair
    # differed -- one window started inside `/ddd...`, the other inside
    # `layout.gds`. Line-aligned they are the SAME evidence text.
    assert short == long == body


def test_evidence_tail_never_starts_mid_token():
    mod = _gp_module()
    text = "/" + "q" * 500 + "/proj refused\nbecause the deck is absent\n"
    assert mod._evidence_tail(text) == "because the deck is absent\n"
    # a single line longer than the budget still begins on a token boundary
    assert mod._evidence_tail("alpha " + "z" * 600) == "z" * 400


def test_evidence_tail_leaves_a_short_string_byte_identical():
    mod = _gp_module()
    for s in ("", "rc=1", "refused: no deck\nsecond line\n"):
        assert mod._evidence_tail(s) == s


def _sealed_die(tmp_path, stray=None, frame_inset=0):
    """A 100 x 80 um die, its PDK seal cell with a corner marker octagon drawn
    beyond the die, and the seal step's own measurement of the ring."""
    project = tmp_path / 'project'
    design = {'boundaries': [(68, 20, _rect(10000, 10000, 90000, 70000))]}
    ring = [(81, 1, _rect(0, 0, 100000, 2000)), (81, 1, _rect(0, 78000, 100000, 80000)),
            (81, 1, _rect(0, 0, 2000, 80000)), (81, 1, _rect(98000, 0, 100000, 80000)),
            (81, 51, _rect(-15000, -15000, 15000, 15000))]
    step = project / 'steps/seal_ring_and_die_identification/klayout_sealring'
    before = write_gds(step / 'input.gds', {'chip': dict(design)})
    cells = {'pdk_seal': {'boundaries': ring},
             'chip': {**design, 'srefs': [('pdk_seal', 0, 0)]}}
    after = write_gds(step / 'chip.gds', cells)
    if stray:
        cells = {**cells, 'late_fill': {'boundaries': [(69, 20, _rect(0, 0, 1000, 1000))]}}
        cells['chip'] = {**cells['chip'], 'srefs': [('pdk_seal', 0, 0), ('late_fill', *stray)]}
    final = write_gds(project / 'final.gds', cells)
    offset = {side: float(frame_inset) for side in ('left', 'right', 'down', 'up')}
    (step / 'seal_ring_verification.json').write_text(json.dumps({
        'input': str(before), 'output': str(after), 'die_um': [0.0, 0.0, 100.0, 80.0],
        'ring_layers': ['81/1'], 'verdict': 'PASS',
        'layers': {'81/1': {'ring': True, 'edge_offset_um': offset}}}))
    layout = GEOM.read_layout(final)
    geom = GEOM.summarise(layout, 'chip')
    ev = GP.StepEvidence('KLayout.CheckSize', 'die_origin_and_size', 0, 'KLayout',
                         GP.NOT_DETERMINED, 'original contract')
    frame = GP._seal_die_frame(project, layout, geom)
    GP._step_size(ev, geom, TD.DELIVERABLE_DIE, [0.0, 0.0], [0.0, 0.0, 100.0, 80.0],
                  **({'seal_frame': frame} if frame else {}))
    return ev, geom, project


def test_die_extent_is_the_pdk_seal_frame_not_the_generators_outside_marker(tmp_path):
    ev, geom, project = _sealed_die(tmp_path)
    assert geom['bbox_um'] == [-15.0, -15.0, 100.0, 80.0]       # every layer, marker included
    assert ev.verdict == GP.PASS, ev.evidence
    assert ev.measured['bbox_um'] == [-15.0, -15.0, 100.0, 80.0]
    assert ev.measured['die_frame_um'] == [0.0, 0.0, 100.0, 80.0]
    assert ev.measured['die_frame_ring_layers'] == ['81/1']
    assert ev.measured['seal_generator_cells'] == ['pdk_seal']
    assert ev.measured['seal_generator_bbox_um'] == [-15.0, -15.0, 100.0, 80.0]
    assert ev.measured['design_bbox_um'] == [10.0, 10.0, 90.0, 70.0]
    assert ev.measured['outside_die_frame'] == [] and ev.measured['outside_die_frame_count'] == 0
    # Without the seal step's measurement the whole-layout box is still the die.
    (project / 'steps/seal_ring_and_die_identification/klayout_sealring/seal_ring_verification.json').unlink()
    layout = GEOM.read_layout(project / 'final.gds')
    plain = GP.StepEvidence('KLayout.CheckSize', 'die_origin_and_size', 0, 'KLayout',
                            GP.NOT_DETERMINED, 'original contract')
    assert GP._seal_die_frame(project, layout, geom) is None
    GP._step_size(plain, geom, TD.DELIVERABLE_DIE, [0.0, 0.0], [0.0, 0.0, 100.0, 80.0])
    assert plain.verdict == GP.FAIL and '(-15.0, -15.0)' in plain.evidence


def test_a_shape_outside_the_seal_frame_that_is_not_the_generators_fails_and_is_listed(tmp_path):
    ev, _geom, _project = _sealed_die(tmp_path, stray=(-5000, 20000))
    assert ev.verdict == GP.FAIL
    assert ev.measured['outside_die_frame'] == [{'cell': 'late_fill', 'bbox_um': [-5.0, 20.0, -4.0, 21.0]}]
    assert ev.measured['outside_die_frame_count'] == 1
    assert 'late_fill' in ev.evidence and "not the seal generator's own cells" in ev.evidence


def test_a_seal_frame_that_is_not_the_declared_die_fails(tmp_path):
    ev, _geom, _project = _sealed_die(tmp_path, frame_inset=3)
    assert ev.verdict == GP.FAIL
    assert ev.measured['die_frame_um'] == [3.0, 3.0, 97.0, 77.0]
    assert "PDK seal frame's lower-left is (3.0, 3.0)" in ev.evidence


def test_unreadable_seal_step_layouts_excuse_no_cell(tmp_path):
    ev, _geom, project = _sealed_die(tmp_path)
    step = project / 'steps/seal_ring_and_die_identification/klayout_sealring'
    (step / 'input.gds').unlink()
    layout = GEOM.read_layout(project / 'final.gds')
    geom = GEOM.summarise(layout, 'chip')
    frame = GP._seal_die_frame(project, layout, geom)
    assert frame['generator_cells'] == [] and frame['outside'][0]['cell'] == 'pdk_seal'


@pytest.mark.parametrize('stray', [None, (-5000, 20000)])
@pytest.mark.parametrize('coordinate', [int, Decimal])
def test_the_flow_precheck_entry_measures_the_die_on_the_seal_frame(tmp_path, monkeypatch, stray, coordinate):
    import tapeout_declaration_gen as declaration_gen
    import tapeout_precheck

    _ev, geom, project = _sealed_die(tmp_path, stray=stray)
    monkeypatch.setattr(declaration_gen, 'measure_final', lambda project, gds=None, **kwargs: {
        'verdict': 'PASS', 'gds': str(gds), 'exit_code': 0,
        'measurement': {'database_unit_um': geom['dbu_um'], 'top_cell': 'chip',
                        'bbox_um': geom['bbox_um'], 'width_um': geom['width_um'],
                        'height_um': geom['height_um']}})
    result = tapeout_precheck.execute(project, gds=project / 'final.gds',
                                      config={'DESIGN_NAME': 'chip', 'DIE_AREA': list(map(coordinate, [0, 0, 100, 80]))},
                                      directory=tmp_path / 'out')
    assert json.loads(Path(result['report']).read_text())['verdict'] == result['verdict']
    size = next(row for row in result['checks'] if row['check'] == 'die_origin_and_size')
    assert size['status'] == ('FAIL' if stray else 'PASS'), size['detail']['evidence']
    assert size['detail']['measured']['die_frame_um'] == [0.0, 0.0, 100.0, 80.0]
    assert size['detail']['measured']['outside_die_frame_count'] == (1 if stray else 0)
    assert result['verdict'] == ('FAIL' if stray else 'PASS')


def test_outside_frame_ignores_rotation_rounding_but_not_one_database_unit(tmp_path):
    layout = GEOM.read_layout(write_gds(tmp_path / 'r.gds', {
        'pad': {'boundaries': [(68, 20, _rect(0, 0, 1000, 1000))]},
        'chip': {'srefs': [('pad', 0, 0)]}}))
    assert GEOM.outside_frame(layout, 'chip', (2.9e-11, 0, 1000, 1000))['outside_count'] == 0
    assert GEOM.outside_frame(layout, 'chip', (1, 0, 1000, 1000))['outside_count'] == 1


def _deep_outside_layout(tmp_path, depth):
    _, _, project = _sealed_die(tmp_path)
    cells = {
        'chip': {
            'boundaries': [(68, 20, _rect(10000, 10000, 90000, 70000))],
            'srefs': [('pdk_seal', 0, 0), ('branch_0', 0, 0)],
        },
        'pdk_seal': {'boundaries': [(81, 51, _rect(-15000, -15000, 15000, 15000))]},
        'stray': {'boundaries': [(69, 20, _rect(120000, 10000, 121000, 11000))]},
    }
    for index in range(depth):
        target = f'branch_{index + 1}' if index + 1 < depth else 'stray'
        cells[f'branch_{index}'] = {'srefs': [(target, 0, 0)]}
    layout = GEOM.read_layout(write_gds(project / 'final.gds', cells))
    return project, layout


@pytest.mark.parametrize('depth', [8, 80, 1100])
def test_outside_frame_counts_geometry_through_the_whole_hierarchy(tmp_path, depth):
    _, layout = _deep_outside_layout(tmp_path, depth)
    result = GEOM.outside_frame(layout, 'chip', (0, 0, 100000, 80000), {'pdk_seal'})
    assert result['outside_count'] == 1
    assert result['outside'][0]['cell'] == 'branch_0'
    assert result['rest_bbox'] == (10000, 10000, 121000, 70000)


@pytest.mark.parametrize('depth', [8, 80, 1100])
def test_seal_frame_rejects_deep_outside_geometry_with_complete_extent(tmp_path, depth):
    project, layout = _deep_outside_layout(tmp_path, depth)
    extent = {'examined_top_cell': 'chip', 'dbu_um': 0.001,
              'bbox_um': [-15.0, -15.0, 121.0, 80.0], 'bbox_complete': True}
    frame = GP._seal_die_frame(project, layout, extent)
    ev = GP.StepEvidence('KLayout.CheckSize', 'die_origin_and_size', 0, 'KLayout',
                         GP.NOT_DETERMINED, 'original contract')
    GP._step_size(ev, extent, TD.DELIVERABLE_DIE, [0.0, 0.0],
                  [0.0, 0.0, 100.0, 80.0], seal_frame=frame)
    assert ev.verdict == GP.FAIL
    assert ev.measured['outside_die_frame_count'] == 1


def test_outside_frame_keeps_nested_transforms_array_pitch_shared_cells_and_skips():
    layout = GEOM.Layout(path='controlled-layout', cells={
        'leaf': GEOM.Cell('leaf', [GEOM.Element('BOUNDARY', xy=_rect(0, 0, 10, 20))]),
        'transformed': GEOM.Cell('transformed', [GEOM.Element('SREF', sname='leaf',
            xy=[(100, 20)], mag=2, angle=90, reflect=True)]),
        'array': GEOM.Cell('array', [GEOM.Element('AREF', sname='transformed',
            xy=[(10, 10), (70, 10), (10, 50)], colrow=(3, 2))]),
        'seal': GEOM.Cell('seal', [GEOM.Element('BOUNDARY', xy=_rect(-100, -100, 300, 300))]),
        'chip': GEOM.Cell('chip', [GEOM.Element('SREF', sname='array', xy=[(0, 0)]),
            GEOM.Element('SREF', sname='transformed', xy=[(0, 0)]),
            GEOM.Element('SREF', sname='seal', xy=[(0, 0)])]),
    })
    outside = GEOM.outside_frame(layout, 'chip', (0, 0, 180, 80), {'seal'})
    assert outside['rest_bbox'] == pytest.approx((100, 20, 190, 70))
    assert outside['skipped_bbox'] == (-100, -100, 300, 300)
    assert outside['outside_count'] == 1
    assert outside['outside'][0]['cell'] == 'array'
    assert GEOM.outside_frame(layout, 'chip', (0, 0, 200, 80), {'seal'})['outside_count'] == 0


def test_outside_frame_cycle_terminates_without_hiding_own_geometry_or_counting_skipped_cells(tmp_path):
    layout = GEOM.read_layout(write_gds(tmp_path / 'cycle.gds', {
        'chip': {'srefs': [('a', 0, 0), ('seal', 0, 0)]},
        'a': {'boundaries': [(1, 0, _rect(120, 10, 121, 11))], 'srefs': [('b', 0, 0)]},
        'b': {'srefs': [('a', 0, 0)]},
        'seal': {'boundaries': [(2, 0, _rect(-100, -100, 200, 200))]},
    }))
    result = GEOM.outside_frame(layout, 'chip', (0, 0, 100, 80), {'seal'})
    assert result['outside_count'] == 1
    assert result['rest_bbox'] == (120, 10, 121, 11)
    assert result['skipped_bbox'] == (-100, -100, 200, 200)
    assert result['outside'][0]['cell'] == 'a'
