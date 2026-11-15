import json
import shutil
import subprocess

import pytest

import transition_fault_atpg_run as tdf


pytestmark = pytest.mark.skipif(shutil.which("yosys") is None, reason="Native Yosys required")

LIBERTY = '''library(std) {
cell(STD_AND) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Y) { direction:output; function:"A & B"; }
}
cell(STD_OR) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Y) { direction:output; function:"A | B"; }
}
cell(STD_FF) {
ff(IQ,IQN) { clocked_on:"CK"; next_state:"D"; }
pin(CK) { direction:input; } pin(D) { direction:input; }
pin(Q) { direction:output; function:"IQ"; }
}
}
'''

ALIASES = '''wire n;
(* keep = 1 *) wire alias_a;
(* keep = 1 *) wire alias_b;
(* keep = 1 *) wire input_alias;
(* keep = 1 *) wire output_alias;
STD_AND gate0(.A(input_alias),.B(STATE),.Y(n));
assign input_alias=d;
assign alias_a=n;
assign alias_b=n;
assign y=~n;
assign output_alias=y;
'''

TWO_DRIVERS = '''wire n, other;
(* keep = 1 *) wire alias_a;
(* keep = 1 *) wire alias_b;
(* keep = 1 *) wire input_alias;
(* keep = 1 *) wire output_alias;
(* keep = 1 *) wire held;
(* keep = 1 *) wire [1:0] bus_alias;
STD_AND gate0(.A(input_alias),.B(STATE),.Y(n));
STD_OR gate1(.A(input_alias),.B(STATE),.Y(other));
assign input_alias=d;
assign alias_a=n;
assign alias_b=other;
assign output_alias=y;
assign held=1'b0;
assign bus_alias={n,other};
assign y=~n;
assign z=~other;
'''


@pytest.fixture(autouse=True)
def native_route(monkeypatch):
    monkeypatch.setattr(tdf._CE, "no_container_route", lambda: True)


def _project(tmp_path, body=ALIASES, outputs=("y",)):
    (tmp_path / "cells.lib").write_text(LIBERTY)
    ports = ["clk", "d", *outputs]
    declarations = "input clk;\ninput d;\n" + "".join(f"output {name};\n" for name in outputs)
    source = "module core(" + ",".join(ports) + ");\n" + declarations
    source += "wire q;\nSTD_FF ff0(.CK(clk),.D(d),.Q(q));\n"
    source += body.replace("STATE", "q") + "endmodule\n"
    (tmp_path / "mapped.v").write_text(source)
    cut_ports = ["clk", "d", "ff0", *outputs, "\\ff0.d "]
    cut = "module core(" + ",".join(cut_ports) + ");\n" + declarations
    cut += "input ff0;\noutput \\ff0.d ;\n"
    cut += body.replace("STATE", "ff0") + "assign \\ff0.d =d;\nendmodule\n"
    (tmp_path / "cut.v").write_text(cut)
    return tmp_path


def _produce(project):
    code, report = tdf.run_tdf_atpg(project, "mapped.v", "cut.v", "cells.lib", "core", "clk",
                                     None, None, 0, None, timeout=60, capture_controls={"clk": 0})
    (project / "observed-producer.json").write_text(json.dumps({"exit": code, "report": report}, indent=2))
    return code, report


def _assert_complete(report, sites):
    assert report["verdict"] == "PASS", report
    assert report["scan_flops"] == 1
    assert report["fault_sites_total"] == sites
    assert report["tdf_faults_total"] == sites * 2
    assert report["tdf_faults_sampled"] == report["tdf_faults_graded"] == sites * 2
    assert report["detected"] == report["redundant"] == sites
    assert report["aborted"] == report["ungraded_faults"] == 0
    assert report["fault_sample_applied"] is False
    assert report["floor_pct"] is None and report["ge_floor"] is None
    assert report["tdf_fault_coverage_pct"] == 50
    assert report["tdf_test_coverage_pct"] == 100


def test_native_producer_counts_a_kept_alias_class_once_and_exports_actual_models(tmp_path):
    project = _project(tmp_path)
    code, report = _produce(project)
    assert code == 0, report
    _assert_complete(report, 1)
    assert [fault["verdict"] for fault in report["fault_list"]] == ["DET", "RED"]
    ports = report["native_two_pattern_models"]
    assert ports["capture_controls"] == {"clk": 0}
    assert ports["missing_models"] == [] and len(ports["models"]) == 1
    assert [item["instance"] for item in ports["scan_state"]] == ["ff0"]
    assert [item["port"] for item in ports["primary_output_signals"]] == ["y"]
    expected = {item[key] for item in ports["scan_state"] for key in ("initial", "launch", "capture")}
    expected |= {item[key] for item in ports["primary_output_signals"] for key in ("launch", "capture")}
    model = json.loads((project / ports["models"][0]["path"]).read_text())
    names = {signal["name"].removeprefix("\\") for signal in model["signal"] if isinstance(signal, dict)}
    assert expected <= names


def test_native_producer_keeps_two_driver_bits_and_excludes_port_bus_constant_aliases(tmp_path):
    project = _project(tmp_path, TWO_DRIVERS, ("y", "z"))
    code, report = _produce(project)
    assert code == 0, report
    _assert_complete(report, 2)
    assert len({fault["net"] for fault in report["fault_list"]}) == 2


def test_native_unresolved_requested_fault_stops_without_measured_coverage(tmp_path, monkeypatch):
    project = _project(tmp_path)
    enumerate_faults = tdf.enumerate_tdf_faults

    def append_unresolved(nets):
        return enumerate_faults(nets) + enumerate_faults(["nonexistent_site"])

    monkeypatch.setattr(tdf, "enumerate_tdf_faults", append_unresolved)
    code, report = _produce(project)
    assert code == 1 and report["verdict"] == "ERROR", report
    assert "tdf_fault_coverage_pct" not in report and "tdf_test_coverage_pct" not in report
    log = (project / report["sat_log"]).read_text()
    assert "ERROR:" in log


def _raw(token):
    return token.removeprefix("\\")


def _native_batch(project, site):
    ok, reason = tdf._gate_levelise(project, "cut.v", str(project / "cells.lib"),
                                    "core", "native/flat.v", None, 60)
    assert ok, reason
    flat = (project / "native/flat.v").read_text()
    top, inputs, outputs, pairs = tdf.parse_cut_ports(flat)
    input_names = [_raw(name) for name, _ in inputs]
    (project / "miter.v").write_text(tdf.build_loc_miter(top, inputs, outputs, pairs))
    faults = tdf.enumerate_tdf_faults([site])
    batch = tdf._build_batch_script("native/flat.v", "miter.v", top, faults, input_names,
                                    capture_controls={"clk": 0})
    for relative, text in getattr(batch, "selection_files", {}).items():
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    script = getattr(batch, "script", batch)
    script = script.replace("design -save baseflat", "write_json /work/before.json\ndesign -save baseflat")
    instrumented = []
    polarity = 0
    for line in script.splitlines():
        if line.startswith("sat -prove"):
            instrumented.append(f"write_json /work/after-{polarity}.json")
            polarity += 1
        instrumented.append(line)
    script_path = project / "native-batch.ys"
    script_path.write_text(tdf._local_script(project, "\n".join(instrumented) + "\n"))
    process = subprocess.run(["yosys", "-Q", "-T", "-s", str(script_path)],
                             capture_output=True, text=True, cwd=project)
    log = process.stdout + process.stderr
    (project / "native-batch.log").write_text(log)
    assert process.returncode == 0, log
    grades, _, setup = tdf._parse_batch_log(log, faults, input_names)
    assert setup
    modules = [json.loads((project / filename).read_text())["modules"]["miter"]
               for filename in ("before.json", "after-0.json", "after-1.json")]
    return grades, modules


def _cell_frame(name):
    return name.removeprefix("$flatten\\").split(".", 1)[0]


def _good_connections(module):
    aliases = {}
    for name, wire in module["netnames"].items():
        if name.startswith(("f1.", "g2.")):
            for index, bit in enumerate(wire["bits"]):
                aliases.setdefault(bit, set()).add((name, index))

    def identity(bit):
        return bit if isinstance(bit, str) else tuple(sorted(aliases.get(bit, ())))

    return {name: (cell["type"], cell["parameters"],
                   {pin: tuple(identity(bit) for bit in bits) for pin, bits in cell["connections"].items()})
            for name, cell in module["cells"].items()
            if _cell_frame(name) in ("f1", "g2") and cell["type"] != "$scopeinfo"}


def _assert_fault_isolated(modules, target, alias, decoy=None):
    before, *after = modules
    good = _good_connections(before)
    assert {_cell_frame(name) for name in good} == {"f1", "g2"}
    for module in after:
        wires = module["netnames"]
        target_bits = wires["fb." + target]["bits"]
        assert target_bits == wires["fb." + alias]["bits"]
        assert _good_connections(module) == good
        good_bits = {bit for name, wire in wires.items() if name.startswith(("f1.", "g2."))
                     for bit in wire["bits"]}
        sources = {bit for cell in module["cells"].values() if cell["type"] == "$anyseq"
                   for bit in cell["connections"]["Y"]}
        assert sources <= set(target_bits) and not sources.intersection(good_bits)
        if decoy is not None:
            decoy_bits = wires["fb." + decoy]["bits"]
            assert target_bits != decoy_bits
            assert any(cell["type"] == "$or" and cell["connections"]["Y"] == decoy_bits
                       for name, cell in module["cells"].items() if _cell_frame(name) == "fb")


@pytest.mark.parametrize("site,other_alias", [("alias_a", "alias_b"), ("alias_b", "alias_a"), ("n", "alias_a")])
def test_native_alias_representatives_have_the_same_actual_fault_effect(tmp_path, site, other_alias):
    project = _project(tmp_path)
    grades, modules = _native_batch(project, site)
    assert [(kind, verdict) for _, kind, verdict in grades] == [("STR", "DET"), ("STF", "RED")]
    _assert_fault_isolated(modules, site, other_alias)


@pytest.mark.parametrize("target,decoy", [
    ("site[0]", "site0"),
    ("site*", "site_more"),
    ("site?", "siteQ"),
    ("site/mark", "site_mark"),
    ("site$mark", "site_mark"),
    (r"site\mark", "sitemark"),
])
def test_native_literal_fault_name_cuts_only_its_bit_and_preserves_a_nearby_driver(tmp_path, target, decoy):
    body = '''wire n, other;
(* keep = 1 *) wire target_alias;
''' + "(* keep = 1 *) wire \\" + target + " ;\n"
    body += "(* keep = 1 *) wire \\" + decoy + " ;\n"
    body += '''STD_AND gate0(.A(d),.B(STATE),.Y(n));
STD_OR gate1(.A(d),.B(STATE),.Y(other));
assign target_alias=n;
''' + "assign \\" + target + " =n;\nassign \\" + decoy + " =other;\n"
    body += "assign y=~n;\nassign z=~other;\n"
    project = _project(tmp_path, body, ("y", "z"))
    grades, modules = _native_batch(project, "\\" + target)
    assert [(kind, verdict) for _, kind, verdict in grades] == [("STR", "DET"), ("STF", "RED")]
    _assert_fault_isolated(modules, target, "target_alias", decoy)
