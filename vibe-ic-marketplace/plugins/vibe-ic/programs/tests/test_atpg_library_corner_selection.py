"""Library selection at the public adapters, with native producers replaced."""

import json
from pathlib import Path
import subprocess

import pytest

import flow_atpg
import flow_native_adapters as adapters
import path_delay_fault_atpg_run as pdf


STD = '''library(std) { cell(STD_AND) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Y) { direction:output; function:"A & B"; } } }'''
IO = '''library(io) { cell(IO_IN) {
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }'''


@pytest.fixture
def libraries(tmp_path):
    paths = {name: tmp_path / (name + ".lib")
             for name in ("std", "other_std", "io", "other_io")}
    for name, path in paths.items():
        path.write_text(STD if "std" in name else IO)
    return paths


def _config(libraries, **updates):
    return {"DESIGN_NAME": "core", "CLOCK_PORT": "clk",
            "DEFAULT_CORNER": "nom_tt", "LIB": {"nom_*": [str(libraries["std"])]},
            **updates}


def _run_adapter(tmp_path, monkeypatch, kind, config, *, pad=True, code=0,
                 reason="native functional model rejected"):
    netlist = tmp_path / "core.v"
    netlist.write_text('''module core(input clk, input a, input b, output y);
wire n;
''' + ("IO_IN pad0(.PAD(a), .Y(n));\n" if pad else "assign n = a;\n")
        + "STD_AND gate0(.A(n), .B(b), .Y(y));\nendmodule\n")
    sdc = tmp_path / "clock.sdc"
    sdc.write_text("create_clock -name clk -period 20 [get_ports clk]\n")
    spef = tmp_path / "core.spef"
    spef.write_text('''*SPEF "IEEE 1481-1998"
*DESIGN "core"
*DATE "2026-11-13"
*VENDOR "unit fixture"
*PROGRAM "unit fixture"
*VERSION "1"
*DESIGN_FLOW "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER [ ]
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
*PORTS
clk I
a I
b I
y O
*D_NET n 0.001
*CONN
*I gate0:A I
*CAP
1 gate0:A 0.001
*RES
*END
''')
    state = {"nl": str(netlist), "sdc": str(sdc), "spef": {"*": str(spef)}}
    directory = tmp_path / "step"
    directory.mkdir()
    calls = []
    verdict = "PASS" if code == 0 else "NOT_MEASURED" if code == 2 else "ERROR"
    monkeypatch.setattr(flow_atpg, "_capture_controls", lambda *args: {})

    def transition_run(commands, argv, **kwargs):
        argv = list(map(str, argv))
        calls.append([argv[index + 1] for index, word in enumerate(argv)
                      if word == "--liberty"])
        data = {"verdict": verdict, "reasons": [reason] if code else []}
        if not code:
            data["tdf_test_coverage_pct"] = 100
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(data))
        commands.records.append({"exit_code": code, "log": str(directory / "native.log")})
        return subprocess.CompletedProcess(argv, code)

    def path_run(project, **kwargs):
        calls.append(kwargs["timing_source"]["liberties"])
        assert kwargs["liberty"] == calls[-1][0]
        assert kwargs["sta_netlist"] == "core.v"
        assert kwargs["sdc"] == "clock.sdc" and kwargs["spef"] == "core.spef"
        data = {"verdict": verdict, "reasons": [reason] if code else []}
        if not code:
            data["pdf_sensitised_coverage_pct"] = 100
        return code, data

    monkeypatch.setattr(adapters.Commands, "run", transition_run)
    monkeypatch.setattr(pdf, "run_pdf_atpg", path_run)
    result = getattr(flow_atpg, kind)(tmp_path, directory, state=state, config=config)
    return result, calls


def _assert_selection_missing(result, calls, *details):
    assert calls == [], "Ambiguous library input reached native generation"
    assert result["ran"] is False and result["exit_code"] is None
    assert "early_fault_coverage" not in result.get("metrics", {})
    assert "path_fault_coverage" not in result.get("metrics", {})
    assert all(detail in result["detail"] for detail in details), result["detail"]


def _assert_transport(result, calls, expected):
    assert calls == [[str(path) for path in expected]]
    assert result["ran"] is True and result["exit_code"] == 0
    assert result["native_steps"][0]["status"] == "PASS"


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("shape", ["flat_multiple", "flat_single", "overlap"])
def test_required_pad_needs_one_declared_corner_roster(tmp_path, monkeypatch, libraries, kind, shape):
    pad = ([str(libraries["io"]), str(libraries["other_io"])] if shape == "flat_multiple"
           else [str(libraries["io"])] if shape == "flat_single"
           else {"nom_*": [str(libraries["io"])], "*": [str(libraries["other_io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, _config(libraries, PAD_LIBS=pad))
    _assert_selection_missing(result, calls, "PAD_LIBS", "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_different_matching_main_rosters_are_alternatives(tmp_path, monkeypatch, libraries, kind):
    config = _config(libraries, LIB={"nom_*": [str(libraries["std"])],
                                     "*": [str(libraries["other_std"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config, pad=False)
    _assert_selection_missing(result, calls, "LIB", "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_no_pad_alternate_std_does_not_change_native_inputs(tmp_path, monkeypatch, libraries, kind):
    result, calls = _run_adapter(tmp_path, monkeypatch, kind,
        _config(libraries, EXTRA_LIBS=[str(libraries["other_std"])]), pad=False)
    _assert_transport(result, calls, [libraries["std"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_matching_patterns_with_the_same_pad_roster_transport_once(tmp_path, monkeypatch, libraries, kind):
    pad = {"nom_*": [str(libraries["io"])],
           "*": [str(libraries["io"]), str(libraries["io"])]}
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, _config(libraries, PAD_LIBS=pad))
    _assert_transport(result, calls, [libraries["std"], libraries["io"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("reverse", [False, True])
def test_needed_extra_providers_are_ambiguous_in_either_order(tmp_path, monkeypatch, libraries, kind, reverse):
    extras = [str(libraries["io"]), str(libraries["other_io"])]
    result, calls = _run_adapter(tmp_path, monkeypatch, kind,
        _config(libraries, EXTRA_LIBS=extras[::-1] if reverse else extras))
    _assert_selection_missing(result, calls, "IO_IN", "io.lib", "other_io.lib")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("metadata", ["none", "different_supplies"])
def test_unique_all_corner_extra_keeps_its_own_supply_metadata(tmp_path, monkeypatch, libraries, kind, metadata):
    if metadata == "different_supplies":
        libraries["std"].write_text(STD.replace("library(std) {", '''library(std) {
default_operating_conditions: core;
operating_conditions(core) { process:1; voltage:5.0; temperature:25; }
'''))
        libraries["io"].write_text(IO.replace("library(io) {", '''library(io) {
default_operating_conditions: macro;
operating_conditions(macro) { process:1; voltage:1.8; temperature:85;
power_rail(VDD,1.8); power_rail(VDDIO,3.3); }
'''))
    result, calls = _run_adapter(tmp_path, monkeypatch, kind,
        _config(libraries, EXTRA_LIBS=[str(libraries["io"])]))
    _assert_transport(result, calls, [libraries["std"], libraries["io"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("legacy", ["flat_main_with_default", "pad_without_default"])
def test_legacy_explicit_library_transport_remains_valid(tmp_path, monkeypatch, libraries, kind, legacy):
    config = _config(libraries, LIB=[str(libraries["std"])],
                     PAD_LIBS={"nom_*": [str(libraries["io"])]})
    if legacy == "pad_without_default":
        config.pop("DEFAULT_CORNER")
        config["PAD_LIBS"] = [str(libraries["io"])]
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [libraries["std"], libraries["io"]])


def test_explicit_missing_extra_still_reaches_the_native_reader(tmp_path, monkeypatch, libraries):
    missing = tmp_path / "missing.lib"
    result, calls = _run_adapter(tmp_path, monkeypatch, "transition",
        _config(libraries, EXTRA_LIBS=[str(missing)]), pad=False, code=2,
        reason="native reader could not reach missing.lib")
    assert calls == [[str(libraries["std"]), str(missing)]]
    assert result["ran"] is True and result["exit_code"] == 2
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"
    assert "early_fault_coverage" not in result["metrics"]


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("failure", ["missing_function", "unused_duplicate"])
def test_explicit_roster_native_failures_remain_fail(tmp_path, monkeypatch, libraries, kind, failure):
    if failure == "missing_function":
        libraries["io"].write_text(IO.replace('function:"PAD";', ""))
        reason = "native levelisation cannot resolve functional IO_IN"
    else:
        unused = 'cell(UNUSED) { pin(Y) { direction:output; function:"0"; } }'
        for name in ("std", "io"):
            text = libraries[name].read_text().rstrip()
            libraries[name].write_text(text[:-1] + unused + "}")
        reason = "native Yosys: Re-definition of cell/module UNUSED"
    config = _config(libraries, LIB={"nom_*": [str(libraries["std"]), str(libraries["io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config, code=1, reason=reason)
    assert calls == [[str(libraries["std"]), str(libraries["io"])]]
    assert result["ran"] is True and result["exit_code"] == 1
    assert result["native_steps"][0]["status"] == "FAIL"
    assert not result["metrics"] and reason in result["detail"]
