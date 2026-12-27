"""Source-only A11/A12 calls with installed-directory fixtures."""
import pytest

import _plugin_tree
import analog_a6_native_pv as pv
import analog_native_physical as physical
import pdk_family_identity as identity


@pytest.mark.parametrize("case", [
    "native", "native_root_only", "layout_override", "pv_override", "near_match", "environment", "uppercase_alias",
])
def test_layout_and_pv_selection(tmp_path, monkeypatch, case):
    family = "vendor-process123"
    monkeypatch.setattr(identity, "registry_names", lambda: [family])
    ambient = tmp_path / "ambient"
    (ambient / "unrelated456/libs.tech/ngspice").mkdir(parents=True)
    monkeypatch.setenv("PDK_ROOT", str(ambient))
    root = tmp_path / "configured root"
    steps = {"A12": {"drc_engine": "native"}}
    options = {"pdk": "unrelated456", "config": {"steps": steps},
               "native_config": {"PDK_ROOT": str(root), "PDK": family}}
    if case in ("native_root_only", "uppercase_alias"):
        options["pdk"] = "PROCESS123" if case == "uppercase_alias" else "process123"
        del options["native_config"]["PDK"]
    if case == "near_match":
        options["pdk"] = family
        steps["A12"]["pdk_root"] = str(root)
    if case == "layout_override":
        root = tmp_path / "layout"
        steps["A11"] = {"blocks": {"unit": {"pdk_root": str(root)}}}
    if case == "environment":
        options = {"pdk": "process123", "config": {"steps": steps}}
        monkeypatch.setenv("PDK_ROOT", f"  {root} \t")
    pv_root = root
    if case == "pv_override":
        pv_root = tmp_path / "verification"
        steps["A12"]["pdk_root"] = str(pv_root)
    for directory in {root, pv_root}:
        installed = family + "0" if case == "near_match" else family
        (directory / installed / "libs.tech/ngspice").mkdir(parents=True)
    block, _ = physical._paths(tmp_path, "unit")
    block.mkdir(parents=True)
    (block / "unit.gds").write_bytes(b"fixture")
    seen = []

    def observe(project, name, resolved, **kwargs):
        seen.append(resolved["pdk_root"])
        return {"drc": {"verdict": "FAIL"}}

    monkeypatch.setattr(pv, "run_block_pv", observe)

    def run(program, argv, **kwargs):
        if program == "analog_a5_layout_emit.py":
            assert argv[argv.index("--family") + 1] == family
            if case == "environment":
                assert "--pdk-root" not in argv
            else:
                assert argv[argv.index("--pdk-root") + 1] == str(root)
            return {"returncode": 69}
        return {"returncode": physical.main(argv)}

    physical.run_step("A11", tmp_path, {"name": "unit"}, options, run)
    result = physical.run_step("A12", tmp_path, {"name": "unit"}, options, run)
    assert seen == ([] if case == "near_match" else [str(pv_root / family)])
    assert result["status"] == ("NOT_MEASURED" if case == "near_match" else "FAIL")


def test_named_pv_uses_configured_runtime_root(tmp_path, monkeypatch):
    import analog_pdk_availability as availability

    calls = []

    def listing(container):
        def entries(path):
            calls.append((container, path))
            return []
        return entries

    monkeypatch.setattr(availability, "_docker_lister", listing)
    result = physical._pv(tmp_path, "unit", "runtime", "", "process123",
                          {"pdk_root": "/mounted pdks"})
    assert calls == [("runtime", "/mounted pdks")]
    assert result["status"] == "NOT_MEASURED"
