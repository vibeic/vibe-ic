"""Family-agnostic corner-sweep deck-context consumption (v1.4.27).

The v1.4.24 resolver (analog_pdk_availability) DECIDES the native PDK path;
analog_pdk_deck_context CONSUMES it so the emitted ngspice deck's model-lib
include, corner SECTION names, and DEVICE MAP come from the RESOLVED family —
never a hardcoded sky130 literal against a foreign lib.

Fixtures (per the batch spec):
  (i)   a staged custom family emits decks including ITS libs / sections /
        devices (family-agnostic device mapping parsed from the resolved libs);
  (ii)  the sky130 container family is UNCHANGED (bit-identical regression);
  (iii) an unresolvable device role → honest NEEDS_NATIVE_TEMPLATE failure,
        NEVER a cross-family sky130 deck.

NDA hygiene: SYNTHETIC family names only (MyFoundry X180 etc.) — no NDA token.
"""
from __future__ import annotations

import sys
import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import analog_pdk_availability as APA          # noqa: E402
import analog_pdk_deck_context as APDC          # noqa: E402
import analog_real_corner_sweep as ARS          # noqa: E402


# ── synthetic custom PDK model libs (subckt-based, sectioned) ───────────────

def _custom_lib_text(nch="myfoundry_x180_nch", pch="myfoundry_x180_pch",
                     sections=("ss", "tt", "ff")) -> str:
    out = ["* MyFoundry X180 synthetic model lib (NO NDA content)"]
    for sec in sections:
        out.append(f".lib {sec}")
        out.append(f".subckt {nch} d g s b w=1 l=1")
        out.append(".ends")
        out.append(f".subckt {pch} d g s b w=1 l=1")
        out.append(".ends")
        out.append(".endl")
    return "\n".join(out) + "\n"


def _custom_res(lib_path="/pdk/myfoundry_x180.lib"):
    return {"available": True, "source": "project_custom_pdk",
            "family": "myfoundryx180", "target": "MyFoundry X180 (custom node)",
            "spice_libs": [lib_path], "spice_lib": lib_path,
            "drc_deck": None, "lvs_deck": None}


# ── (ii) sky130 known family — bit-identical regression ─────────────────────

def test_sky130_known_family_unchanged():
    ctx = APDC.resolve_deck_context("sky130")
    assert ctx.status == "OK"
    assert ctx.source == "known_family"
    assert ctx.device_map == {"nmos": "sky130_fd_pr__nfet_01v8",
                              "pmos": "sky130_fd_pr__pfet_01v8"}
    assert ctx.typ_section == "tt"
    assert [c[0] for c in ctx.process_corners] == ["ss", "tt", "ff"]
    assert ctx.model_lib.endswith("sky130.lib.spice")


def test_sky130_render_deck_is_byte_identical_to_no_context():
    """A deck rendered with the known-sky130 device map == a deck rendered with
    devices=None (the pre-v1.4.27 path). No sky130 literal is disturbed."""
    ctx = APDC.resolve_deck_context("sky130")
    a, _ = ARS.render_deck("ldo", "u_ldo", "sky130", "/x.lib", "tt",
                           "m_pass", 40, devices=ctx.device_map)
    b, _ = ARS.render_deck("ldo", "u_ldo", "sky130", "/x.lib", "tt",
                           "m_pass", 40, devices=None)
    assert a == b
    assert "sky130_fd_pr__nfet_01v8" in a and "sky130_fd_pr__pfet_01v8" in a


def test_default_no_resolver_is_known_family():
    """No L19 target / no resolver result → known open-PDK fast path (the
    common case; every existing sky130 project stays on the unchanged path)."""
    ctx = APDC.resolve_deck_context("sky130", res=None)
    assert ctx.source == "known_family"
    ctx2 = APDC.resolve_deck_context("sky130",
                                     res={"available": False, "source": None})
    assert ctx2.source == "known_family"


# ── (i) staged custom family emits ITS libs / sections / devices ────────────

def test_custom_family_parses_own_devices_and_sections():
    lib = _custom_lib_text()
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.status == "OK"
    assert ctx.source == "project_custom_pdk"
    assert ctx.device_map == {"nmos": "myfoundry_x180_nch",
                              "pmos": "myfoundry_x180_pch"}
    assert ctx.corner_sections == ["ss", "tt", "ff"]
    assert ctx.typ_section == "tt"
    assert ctx.model_lib == "/pdk/myfoundry_x180.lib"


def test_custom_family_deck_carries_family_devices_not_sky130():
    lib = _custom_lib_text()
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    deck, _ = ARS.render_deck("ldo", "u_ldo", "custom", ctx.model_lib,
                              ctx.typ_section, "m_pass", 40,
                              devices=ctx.device_map)
    assert "myfoundry_x180_nch" in deck
    assert "myfoundry_x180_pch" in deck
    assert "sky130_fd_pr" not in deck        # NO cross-family sky130 literal


def test_custom_family_nonstandard_section_names():
    """A custom family whose sections are slow/typ/fast (not ss/tt/ff) still
    resolves — the nominal + process corners come from ITS sections."""
    lib = _custom_lib_text(sections=("slow", "typ", "fast"))
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.status == "OK"
    assert ctx.typ_section == "typ"
    assert [c[0] for c in ctx.process_corners] == ["slow", "typ", "fast"]


def test_custom_family_end_to_end_via_resolver(tmp_path):
    """Full chain: stage a custom PDK on disk → APA.resolve_pdk (rung 1) →
    resolve_deck_context reads the staged lib locally (no injected reader)."""
    sp = tmp_path / "input" / "pdk" / "spice"
    sp.mkdir(parents=True)
    (sp / "myfoundry_x180.lib").write_text(_custom_lib_text())
    res = APA.resolve_pdk("MyFoundry X180 (custom node)", project=str(tmp_path))
    assert res["available"] and res["source"] == "project_custom_pdk"
    ctx = APDC.resolve_deck_context("sky130", res=res)   # local reader
    assert ctx.status == "OK"
    assert ctx.device_map["nmos"] == "myfoundry_x180_nch"
    assert ctx.device_map["pmos"] == "myfoundry_x180_pch"


# ── (iii) unresolvable role → honest NEEDS_NATIVE_TEMPLATE, never sky130 ─────

def test_missing_pmos_role_is_needs_native_template():
    lib = ".lib tt\n.subckt onlyfoundry_nch d g s b\n.ends\n.endl\n"
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.status == "NEEDS_NATIVE_TEMPLATE"
    assert "pmos" in ctx.unresolved_roles
    assert ctx.work_items
    assert any("NEEDS_NATIVE_TEMPLATE" in w for w in ctx.work_items)


def test_model_only_devices_are_not_template_compatible():
    """A `.model`-only lib (no `.subckt` wrapper) is NOT compatible with the
    templates' `X<inst> ... <subckt> w= l=` instantiation → honest fail."""
    lib = ".lib tt\n.model nch nmos\n.model pch pmos\n.endl\n"
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.status == "NEEDS_NATIVE_TEMPLATE"
    assert set(ctx.unresolved_roles) == {"nmos", "pmos"}


def test_three_terminal_mos_is_rejected():
    """A subckt named like a MOS but with <4 terminals cannot host the d/g/s/b
    templates → the role stays unresolved (never silently substituted)."""
    lib = (".lib tt\n.subckt foundry_nch d g s\n.ends\n"
           ".subckt foundry_pch d g s b\n.ends\n.endl\n")
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.status == "NEEDS_NATIVE_TEMPLATE"
    assert "nmos" in ctx.unresolved_roles      # 3-terminal nch rejected
    assert "pmos" not in ctx.unresolved_roles  # 4-terminal pch accepted


def test_unreadable_libs_are_needs_native_template():
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: None)
    assert ctx.status == "NEEDS_NATIVE_TEMPLATE"
    assert any("not readable" in w or "no readable" in w for w in ctx.work_items)


# ── unit coverage of the parse/role/section primitives ──────────────────────

def test_parse_devices_subckt_and_model():
    text = (".subckt fam_nfet_x d g s b w=1 l=1\n.ends\n"
            ".model fam_res r\n")
    dev = APDC.parse_devices(text)
    assert dev["subckts"]["fam_nfet_x"] == 4
    assert dev["models"]["fam_res"] == "r"


def test_assign_role_ambiguous_is_unassigned():
    # a name matching BOTH n- and p- tokens is left unassigned (honest)
    assert APDC._assign_role("fam_nfet_x") == "nmos"
    assert APDC._assign_role("fam_pfet_x") == "pmos"
    # a name carrying BOTH an n- and a p- token is ambiguous → unassigned
    assert APDC._assign_role("fam_nfet_pfet_dual") is None


def test_required_roles_from_template():
    # bandgap uses only nfet devices → nmos-only required (no pmos gate)
    assert ARS._template_required_roles("bandgap") == ("nmos",)
    # ldo uses both
    assert set(ARS._template_required_roles("ldo")) == {"nmos", "pmos"}


def test_nmos_only_family_ok_for_nmos_only_block():
    """An nmos-only family resolves for an nmos-only template (bandgap) — the
    per-template required-roles gate does not demand a pmos it never uses."""
    lib = ".lib tt\n.subckt fam_nch d g s b\n.ends\n.endl\n"
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), required=("nmos",), reader=lambda p: lib)
    assert ctx.status == "OK"
    assert ctx.device_map == {"nmos": "fam_nch"}


# ── v1.4.58 (commercial-analog): CROSS-FILE COMPOSED corner entry-point lib ──
#
# A foundry that ships a CORNER ENTRY-POINT lib (`corner<X>.lib`) whose top-level
# corner sections cross-file-COMPOSE the device / noise / passive / diode
# sub-sections — while ALSO shipping the device building-block sub-libs — must
# select the ENTRY-POINT lib + its composed corner section, never a sub-lib's
# per-section (that per-section is NOT a self-contained corner → ngspice aborts
# `unknown subckt` / `Undefined parameter`). SYNTHETIC family (NO NDA content).

def _stage_two_lib_composed(tmp_path, pmos_terms="d g s b sub"):
    """Write a device building-block sub-lib + a cross-file corner entry-point
    lib to a staged input/pdk/spice tree. The sub-lib DEFINES the devices (5-term
    pmos to exercise the substrate-node injection); the entry-point lib is a PURE
    composition (no own devices) whose `tt/ss/ff` sections `.lib`-include the
    sub-lib's sections cross-file, plus a noise-flag stub section that carries NO
    device (the pre-fix mis-pick)."""
    sp = tmp_path / "input" / "pdk" / "spice"
    sp.mkdir(parents=True)
    dev = ["* synthetic device building-block sub-lib (NO NDA content)"]
    for sec in ("tt", "ss", "ff"):
        dev += [f".lib {sec}", ".param corner_p=0",
                ".subckt x_myfab_nch d g s b", ".ends",
                f".subckt x_myfab_pch {pmos_terms}", ".ends", ".endl"]
        # a noise-flag STUB section (no devices) — the pre-fix mis-pick
        dev += [f".lib noiseflag_{sec}", ".param nflag=0", ".endl"]
    (sp / "dev_x180.lib").write_text("\n".join(dev) + "\n")
    ent = ["* synthetic corner ENTRY-POINT lib (pure composition, NO devices)"]
    for sec in ("tt", "ss", "ff"):
        ent += [f".lib {sec}",
                f".lib 'dev_x180.lib' {sec}",
                f".lib 'dev_x180.lib' noiseflag_{sec}",
                ".endl"]
    (sp / "corner_x180.lib").write_text("\n".join(ent) + "\n")
    return sp


def test_composed_corner_entry_point_is_preferred(tmp_path):
    _stage_two_lib_composed(tmp_path)
    res = APA.resolve_pdk("MyFab X180 (custom node)", project=str(tmp_path))
    assert res["available"] and res["source"] == "project_custom_pdk"
    ctx = APDC.resolve_deck_context("sky130", res=res)   # local reader
    assert ctx.status == "OK"
    # the ENTRY-POINT composition lib wins over the device sub-lib …
    assert Path(ctx.model_lib).name == "corner_x180.lib"
    # … and typ is a COMPOSED corner section, NOT the noise-flag stub.
    assert ctx.typ_section == "tt"
    assert [c[0] for c in ctx.process_corners] == ["ss", "tt", "ff"]
    assert ctx.device_map == {"nmos": "x_myfab_nch", "pmos": "x_myfab_pch"}


def test_composed_corner_reports_extra_pmos_terminal(tmp_path):
    """A 5-terminal pmos (`d g s b sub`) is reported in device_terminals so the
    deck emitter can inject the substrate tie."""
    _stage_two_lib_composed(tmp_path, pmos_terms="d g s b sub")
    res = APA.resolve_pdk("MyFab X180 (custom node)", project=str(tmp_path))
    ctx = APDC.resolve_deck_context("sky130", res=res)
    assert ctx.device_terminals.get("pmos") == 5
    assert ctx.device_terminals.get("nmos") == 4


def test_single_lib_custom_family_unchanged_by_composed_logic():
    """A single-file sectioned sub-lib (no cross-file composition) is untouched:
    it is its own primary, mapped over its own sections (regression guard)."""
    lib = _custom_lib_text()
    ctx = APDC.resolve_deck_context(
        "sky130", res=_custom_res(), reader=lambda p: lib)
    assert ctx.model_lib == "/pdk/myfoundry_x180.lib"
    assert ctx.typ_section == "tt"
    assert ctx.device_terminals == {"nmos": 4, "pmos": 4}


def test_parse_composed_corner_sections_cross_file_only():
    """Only a section whose body includes a DIFFERENT file is a composed corner;
    a section that only includes its OWN file is a plain sub-section."""
    text = ("* lib\n"
            ".lib ttt\n.lib 'other.lib' tt\n.endl\n"          # cross-file
            ".lib tt_tn\n.lib 'self.lib' mos_tn\n.endl\n"      # self-only
            ".lib noiseflag_tt\n.param x=0\n.endl\n")          # no include
    got = APDC.parse_composed_corner_sections("self.lib", text)
    assert got == ["ttt"]


# ── v1.4.58: render_deck injects the extra substrate node(s) ─────────────────

def test_render_deck_injects_extra_substrate_node():
    """A device_terminals pmos=5 makes render_deck append one ground `0` node
    before the pmos subckt name on every 4-node instantiation line; nmos (4) is
    untouched. No injection when device_terminals is absent (byte-identical)."""
    devices = {"nmos": "fab_nch", "pmos": "fab_pch"}
    deck, _ = ARS.render_deck("ldo", "u_ldo", "custom", "/x.lib", "tt",
                              "m_pass", 40, devices=devices,
                              device_terminals={"nmos": 4, "pmos": 5})
    for ln in deck.splitlines():
        if ln.startswith("xmp") and "fab_pch" in ln:    # a pmos instantiation
            # 5-term pmos line now carries inst + 5 nodes before the subckt name
            head = ln.split("fab_pch")[0].split()
            assert len(head) == 6, ln
        if ln.startswith("xmn") and "fab_nch" in ln:    # a 4-term nmos: inst+4
            head = ln.split("fab_nch")[0].split()
            assert len(head) == 5, ln                   # NOT over-injected


def test_render_deck_no_terminal_injection_is_byte_identical():
    """device_terminals=None (or all 4) leaves the deck byte-identical to the
    pre-fix render (the sky130 4-terminal path is unchanged)."""
    devices = {"nmos": "fab_nch", "pmos": "fab_pch"}
    a, _ = ARS.render_deck("ldo", "u_ldo", "custom", "/x.lib", "tt",
                           "m_pass", 40, devices=devices)
    b, _ = ARS.render_deck("ldo", "u_ldo", "custom", "/x.lib", "tt",
                           "m_pass", 40, devices=devices,
                           device_terminals={"nmos": 4, "pmos": 4})
    assert a == b


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_custom_context_binds_curated_two_terminal_diode_from_sectioned_library(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    mos = tmp_path / 'mos.lib'
    diode = tmp_path / 'diode.lib'
    mos.write_text('.lib mos_tt\n.subckt example_nmos d g s b\n.ends example_nmos\n.endl mos_tt\n')
    diode.write_text('.lib diode_tt\n.subckt foundry_protect anode cathode\n.ends foundry_protect\n.endl diode_tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(mos), str(diode)]}, required=('nmos', 'diode'))
    assert ctx.status == 'OK', ctx.work_items
    assert ctx.device_map['diode'] == 'foundry_protect'
    assert ctx.device_terminals['diode'] == 2
    assert any(str(diode) == path and section == 'diode_tt' for path, section in ctx.deck_loads)


def test_curated_diode_without_sectioned_model_is_not_assumed_loadable(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    model = tmp_path / 'model.lib'
    model.write_text('.subckt foundry_protect anode cathode\n.ends foundry_protect\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(model)]}, required=('diode',))
    assert ctx.status == 'NEEDS_NATIVE_TEMPLATE'


def test_curated_diode_requires_the_exact_two_terminal_model(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    model = tmp_path / 'model.lib'
    model.write_text('.lib tt\n.subckt foundry_protect a b c\n.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(model)]}, required=('diode',))
    assert ctx.status == 'NEEDS_NATIVE_TEMPLATE'
    assert 'diode' not in ctx.device_map


def test_curated_diode_must_exist_in_selected_corner_section(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    model = tmp_path / 'model.lib'
    model.write_text('.lib tt\n.param x=1\n.endl tt\n.lib ff\n'
                     '.subckt foundry_protect a b\n.ends foundry_protect\n.endl ff\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(model)]}, required=('diode',))
    assert ctx.status == 'NEEDS_NATIVE_TEMPLATE'
    assert 'diode' not in ctx.device_map


def test_diode_loader_uses_selected_section_even_if_primary_union_contains_it(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    primary = tmp_path / 'primary.lib'
    actual = tmp_path / 'actual.lib'
    primary.write_text('.lib tt\n.subckt example_nmos d g s b\n.ends example_nmos\n.endl tt\n'
                       '.lib ff\n.subckt foundry_protect a b\n.ends foundry_protect\n.endl ff\n')
    actual.write_text('.lib tt\n.subckt foundry_protect a b\n.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(primary), str(actual)]}, required=('nmos', 'diode'))
    assert ctx.status == 'OK', ctx.work_items
    assert (str(actual), 'tt') in ctx.deck_loads


def test_curated_diode_follows_only_referenced_nested_corner(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    wrapper = tmp_path / 'corner.lib'
    inner = tmp_path / 'inner.lib'
    inner.write_text('.lib selected\n.subckt foundry_protect a b\n.ends foundry_protect\n.endl selected\n')
    wrapper.write_text('.lib tt\n.lib "inner.lib" selected\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(wrapper), str(inner)]}, required=('diode',))
    assert ctx.status == 'OK', ctx.work_items
    assert ctx.device_map['diode'] == 'foundry_protect'
    assert (str(wrapper), 'tt') in ctx.deck_loads


def test_curated_diode_rejects_continued_third_terminal(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    lib = tmp_path / 'model.lib'
    lib.write_text('.lib tt\n.subckt foundry_protect a b\n+ c\n.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(lib)]}, required=('diode',))
    assert ctx.status == 'NEEDS_NATIVE_TEMPLATE'
    assert 'diode' not in ctx.device_map


def test_adding_curated_diode_does_not_change_existing_mos_library(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    preferred, alternate = tmp_path / 'a_preferred.lib', tmp_path / 'z_alternate.lib'
    preferred.write_text('.lib tt\n.subckt example_nmos d g s b\n.ends example_nmos\n.endl tt\n')
    alternate.write_text('.lib tt\n.subckt example_nmos d g s b sub\n.ends example_nmos\n'
                         '.subckt foundry_protect a b\n.ends foundry_protect\n.endl tt\n')
    res = {'source': 'project_custom_pdk', 'family': 'example', 'spice_libs': [str(preferred), str(alternate)]}
    before = APDC.custom_family_context(res, required=('nmos',))
    after = APDC.custom_family_context(res, required=('nmos', 'diode'))
    assert after.status == 'OK', after.work_items
    assert (after.model_lib, after.device_map['nmos'], after.device_terminals['nmos']) == (
        before.model_lib, before.device_map['nmos'], before.device_terminals['nmos'])
    assert (str(alternate), 'tt') in after.deck_loads


def test_adding_diode_preserves_primary_closure_mos_election(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    primary, alternate = tmp_path / 'primary.lib', tmp_path / 'alternate.lib'
    primary.write_text('.lib tt\n.subckt example_nmos_z d g s b\n.ends example_nmos_z\n'
                       '.subckt example_pmos d g s b\n.ends example_pmos\n.endl tt\n')
    alternate.write_text('.lib tt\n.subckt example_nmos_a d g s b\n.ends example_nmos_a\n'
                         '.subckt foundry_protect a b\n.ends foundry_protect\n.endl tt\n')
    res = {'source': 'project_custom_pdk', 'family': 'example', 'spice_libs': [str(primary), str(alternate)]}
    before = APDC.custom_family_context(res, required=('nmos', 'pmos'))
    after = APDC.custom_family_context(res, required=('nmos', 'pmos', 'diode'))
    assert after.status == 'OK', after.work_items
    assert after.model_lib == before.model_lib
    assert after.device_map['nmos'] == before.device_map['nmos']
    assert after.device_terminals['nmos'] == before.device_terminals['nmos']


@pytest.mark.parametrize('intervening', ['\n', '* ignored between lines\n',
                                         '* first comment\n\n* second comment\n'])
def test_curated_diode_rejects_third_terminal_after_ignored_lines(tmp_path, monkeypatch, intervening):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    lib = tmp_path / 'model.lib'
    lib.write_text('.lib tt\n.subckt foundry_protect a b\n' + intervening +
                   '+ c\n.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(lib)]}, required=('diode',))
    assert ctx.status == 'NEEDS_NATIVE_TEMPLATE'
    assert 'diode' not in ctx.device_map


def test_curated_two_terminal_continuation_after_comment_remains_usable(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    lib = tmp_path / 'model.lib'
    lib.write_text('.lib tt\n.subckt foundry_protect a b\n* ignored\n\n+ params: area=1\n'
                   '.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(lib)]}, required=('diode',))
    assert ctx.status == 'OK', ctx.work_items
    assert ctx.device_map['diode'] == 'foundry_protect'


def test_curated_two_terminal_diode_can_finish_ports_after_ignored_lines(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    lib = tmp_path / 'model.lib'
    lib.write_text('.lib tt\n.subckt foundry_protect a\n* ignored\n\n+ b\n'
                   '.ends foundry_protect\n.endl tt\n')
    ctx = APDC.custom_family_context({'source': 'project_custom_pdk', 'family': 'example',
        'spice_libs': [str(lib)]}, required=('diode',))
    assert ctx.status == 'OK', ctx.work_items
    assert ctx.device_map['diode'] == 'foundry_protect'
    assert ctx.device_terminals['diode'] == 2
    assert (str(lib), 'tt') in ctx.deck_loads


def test_split_diode_ports_do_not_change_mos_library_selection(tmp_path, monkeypatch):
    import pdk_device_map
    monkeypatch.setattr(pdk_device_map, 'device_map', lambda family: {'diode': 'foundry_protect'})
    primary, alternate = tmp_path / 'a_mos.lib', tmp_path / 'z_diode.lib'
    primary.write_text('.lib tt\n.subckt example_nmos d g s b\n.ends example_nmos\n.endl tt\n')
    alternate.write_text('.lib tt\n.subckt example_nmos d g s b extra\n.ends example_nmos\n'
                         '.subckt foundry_protect a\n* comment\n+ b\n'
                         '.ends foundry_protect\n.endl tt\n')
    resource = {'source': 'project_custom_pdk', 'family': 'example',
                'spice_libs': [str(primary), str(alternate)]}
    before = APDC.custom_family_context(resource, required=('nmos',))
    after = APDC.custom_family_context(resource, required=('nmos', 'diode'))
    assert after.status == 'OK', after.work_items
    assert (after.model_lib, after.device_map['nmos'], after.device_terminals['nmos']) == (
        before.model_lib, before.device_map['nmos'], before.device_terminals['nmos'])
    assert after.device_terminals['diode'] == 2
    assert (str(alternate), 'tt') in after.deck_loads


def test_separate_hv_roles_require_four_terminal_models(tmp_path):
    core, high = tmp_path / 'core.lib', tmp_path / 'high.lib'
    core.write_text('.lib tt\n.subckt sg13_lv_nmos d g s b\n.ends\n'
                    '.subckt sg13_lv_pmos d g s b\n.ends\n.endl tt\n')
    high.write_text('.lib tt\n.subckt sg13_hv_nmos d g s b\n.ends\n'
                    '.subckt sg13_hv_pmos d g s b\n.ends\n.endl tt\n')
    res = dict(source='project_custom_pdk', family='ihp-sg13g2',
               spice_libs=[str(core), str(high)])
    roles = ('nmos', 'pmos', 'nmos_hv', 'pmos_hv')
    ctx = APDC.custom_family_context(res, required=roles)
    assert ctx.status == 'OK', ctx.work_items
    assert {lib for lib, section in ctx.deck_loads} == {str(core), str(high)}
    for mos in ('nmos', 'pmos'):
        assert ctx.device_map[mos] == 'sg13_lv_' + mos
        assert ctx.device_map[mos + '_hv'] == 'sg13_hv_' + mos
    high.write_text(high.read_text().replace('sg13_hv_pmos d g s b', 'sg13_hv_pmos d g s'))
    bad = APDC.custom_family_context(res, required=roles)
    assert 'pmos_hv' not in bad.device_map
    assert bad.status != 'OK'
