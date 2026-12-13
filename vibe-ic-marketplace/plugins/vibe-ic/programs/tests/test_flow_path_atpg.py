"""Native path-delay inputs, result limits and incomplete SAT output handling."""

import pytest

import flow_engine as engine
import flow_native_adapters as adapters
import path_delay_fault_atpg_run as pdf


@pytest.mark.parametrize("code,verdict,coverage,expected", [
    (0, "PASS", 100, "PASS"), (0, "PASS", 70, "FAIL"),
    (1, "ERROR", None, "FAIL"), (0, "NOT_APPLICABLE", None, "NOT_MEASURED"),
    (2, "NOT_MEASURED", None, "NOT_MEASURED"),
    (0, "PASS", None, "NOT_MEASURED"), (0, "PASS", float("nan"), "NOT_MEASURED"),
])
def test_path_row_reads_native_result(tmp_path, monkeypatch, code, verdict, coverage, expected):
    netlist, sdc, spef, library = [tmp_path / name for name in ("core.v", "clock.sdc", "core.spef", "cells.lib")]
    for path in (netlist, sdc, spef, library):
        path.write_text("")
    calls = []

    def run(project, **kwargs):
        calls.append(kwargs)
        assert kwargs["sta_netlist"] == "core.v" and kwargs["spef"] == "core.spef"
        assert kwargs["k"] == 0 and kwargs["floor"] is None
        assert kwargs["timing_fraction"] == pdf.TIMING_FRACTION_DEFAULT
        assert kwargs["timing_source"] == {"corner": "nom_tt", "liberties": [str(library)]}
        assert "native_" in kwargs["flat_rel"]
        return code, {"verdict": verdict, "pdf_sensitised_coverage_pct": coverage}

    monkeypatch.setattr(pdf, "run_pdf_atpg", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "path_delay_atpg")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(netlist), "sdc": str(sdc), "spef": {"nom_*": str(spef)}},
        config={"DESIGN_NAME": "core", "CLOCK_PORT": "clk", "DEFAULT_CORNER": "nom_tt",
                "LIB": {"*_tt": [str(library)]}}))
    assert len(calls) == 1
    checks = [{**check, "limit": {"min": 80}} for check in row["observations"]]
    measured = engine.measure(checks, native.metrics, {}, {"requires_path_atpg": True})
    assert engine.evaluate(native, measured) == expected


@pytest.mark.parametrize("fresh", [True, False])
def test_generated_sta_script_uses_local_input_paths(tmp_path, monkeypatch, fresh):
    library = tmp_path / "cells.lib"
    library.write_text("")
    monkeypatch.setattr(pdf._tdf._CE, "no_container_route", lambda: True)
    report = tmp_path / "phase2/stage2/dft/pdf/sta_paths.rpt"
    report.parent.mkdir(parents=True)
    report.write_text("Startpoint: stale_ff\n")

    def run(project, command, **kwargs):
        text = (project / "phase2/stage2/dft/pdf/_pdf_sta.tcl").read_text()
        assert "/work/" not in text
        assert str(project / "routed.v") in text
        if fresh:
            report.write_text("Startpoint: ff0\n")
        return 0, "", ""

    monkeypatch.setattr(pdf._tdf, "_run_in_docker", run)
    ok, text, _ = pdf._run_opensta_paths(tmp_path, "routed.v", "clock.sdc", "routed.spef",
        str(library), "core", 32, None, 1800)
    assert ok is fresh
    assert text == ("Startpoint: ff0\n" if fresh else "")


@pytest.mark.parametrize("complete,code,floor,grade,expected,coverage", [
    (True, 0, 80, "DET", 0, 100), (False, 0, 80, "DET", 2, None),
    (True, 0, 80, "truncated", 2, None),
    (True, 1, 80, "DET", 1, None), (True, 0, None, "ABORT", 0, 0),
    (True, 0, 80, "ABORT", 1, 0), (True, 0, None, "RED", 2, None),
])
def test_pdf_requires_native_grades_before_reporting_coverage(tmp_path, monkeypatch, complete, code, floor, grade, expected, coverage):
    for name in ("netlist.v", "clock.sdc", "routed.spef", "flat.v"):
        (tmp_path / name).write_text("create_clock -period 20 [get_ports clk]\n")
    monkeypatch.setattr(pdf._tdf, "_selected_sequential_cells", lambda *a, **k: (None, "unit"))
    monkeypatch.setattr(pdf._tdf, "_ensure_cut", lambda *a, **k: (True, "unit"))
    monkeypatch.setattr(pdf._tdf, "parse_cut_ports", lambda *a: ("core", [("a", 1)], [("z", 1)], [("ff0", "d", "q")]))
    monkeypatch.setattr(pdf, "_run_opensta_paths", lambda *a, **k: (True, "", "unit"))
    monkeypatch.setattr(pdf, "parse_sta_paths", lambda *a: [{"startpoint": "ff0", "endpoint": "z",
        "start_kind": "ff", "start_edge": "^", "end_kind": "po", "end_edge": "^", "arrival": 8,
        "slack": 12, "required": 20, "hops": []}])
    monkeypatch.setattr(pdf, "build_pdf_miter", lambda *a: "module unit; endmodule\n")
    monkeypatch.setattr(pdf._tdf, "_detect_sat_solver", lambda *a, **k: "")
    terminal = {
        "DET": "SAT proof finished - model found: FAIL!\n",
        "RED": "SAT proof finished - no model found: SUCCESS!\n",
        "ABORT": "Interrupted SAT solver: TIMEOUT!\n",
        "truncated": "",
    }
    transcript = "VIBEICPDF 0 nr\n" + terminal["DET" if grade == "truncated" else grade]
    if complete:
        transcript += "VIBEICPDF 0 r\n" + terminal[grade]
    monkeypatch.setattr(pdf._tdf, "_run_in_docker", lambda *a, **k: (code, transcript, ""))
    rc, result = pdf.run_pdf_atpg(tmp_path, "netlist.v", "cut.v", "flat.v", "netlist.v",
        "clock.sdc", "routed.spef", "cells.lib", "core", "clk", None, 16, floor, .3, None)
    assert rc == expected
    if not complete or code or grade == "truncated":
        assert "pdf_sensitised_coverage_pct" not in result
    else:
        assert result["pdf_sensitised_coverage_pct"] == coverage
        assert result["ge_floor"] == (None if floor is None else grade == "DET")


@pytest.mark.parametrize("code,verdict,coverage,expected", [
    (0, "PASS", 100, "NOT_MEASURED"), (0, "PASS", 70, "NOT_MEASURED"),
    (1, "ERROR", None, "FAIL"), (0, "NOT_APPLICABLE", None, "NOT_MEASURED"),
    (0, "PASS", None, "NOT_MEASURED"), (0, "PASS", float("nan"), "NOT_MEASURED"),
])
def test_sdd_row_keeps_plugin_weighted_grade_diagnostic(tmp_path, monkeypatch, code, verdict, coverage, expected):
    import sdd_atpg_run as sdd
    import json
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_TEST.json").write_text(json.dumps({"fields": {
        "sdd_margin_fraction": sdd.SDD_MARGIN_FRACTION_DEFAULT}}))

    source = tmp_path / "reports/phase2/dft/path_delay_coverage.json"
    source.parent.mkdir(parents=True)
    source.write_text("{}")
    calls = []

    def run(project, args, pdk_dir):
        calls.append(args)
        assert args.dt2_json == str(source)
        assert args.margin_fraction == sdd.SDD_MARGIN_FRACTION_DEFAULT
        assert args.no_run_dt1 and args.margin_ns is None
        return code, {"verdict": verdict, "sdd_slack_weighted_coverage_pct": coverage,
                      "sdd_binary_strong_coverage_pct": 0, "margin_fraction": args.margin_fraction}

    monkeypatch.setattr(sdd, "run_sdd_atpg", run)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "small_delay_defect_atpg")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        config={"DESIGN_NAME": "core", "CLOCK_PORT": "clk"}))
    assert len(calls) == 1
    checks = [{**check, "limit": {"min": 80}} for check in row["observations"]
              if check["metric"] == "sdd_graded_fault_coverage"]
    measured = engine.measure(checks, native.metrics, {}, {"requires_sdd": True})
    assert engine.evaluate(native, measured) == expected
    if coverage is not None and coverage == coverage:
        assert native.metrics["sdd_slack_weighted_coverage_pct"] == coverage
        assert "sdd_graded_fault_coverage" not in native.metrics


def test_sdd_missing_upstream_measurement_is_unmeasured(tmp_path, monkeypatch):
    import sdd_atpg_run as sdd

    monkeypatch.setattr(sdd, "run_sdd_atpg", lambda *args: pytest.fail("No native timing report exists"))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "small_delay_defect_atpg")
    result = adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
                              config={"DESIGN_NAME": "core", "CLOCK_PORT": "clk"})
    assert not result["ran"]


def test_the_population_is_the_longest_path_into_every_endpoint():
    paths = [{"start_kind": "ff", "arrival": float(n), "endpoint": f"e{n}"} for n in range(40)]
    selected, meta = pdf.select_topk_paths(paths, 0)
    assert len(selected) == 40 and meta["k_selected"] == meta["loc_launchable_paths"] == 40


@pytest.mark.parametrize("truncated", [False, True])
def test_pdf_requires_every_opensta_path_record(tmp_path, monkeypatch, truncated):
    from test_path_delay_fault_atpg import STA_RPT

    # One complete register-to-output path, optionally followed by a path
    # truncated before OpenSTA finishes reporting its data arrival.
    report = STA_RPT.split("Startpoint: _419_", 1)[0]
    if truncated:
        report += ("Startpoint: _392_ (rising edge-triggered flip-flop clocked by clk)\n"
                   "Endpoint: q (output port clocked by clk)\n"
                   "   0.0010    0.0489    0.2075    0.2075 ^ _392_/Q (DFFHQD1)\n")
    for name in ("netlist.v", "clock.sdc", "routed.spef", "flat.v"):
        (tmp_path / name).write_text("create_clock -period 20 [get_ports clk]\n")
    monkeypatch.setattr(pdf._tdf, "_selected_sequential_cells", lambda *a, **k: (None, "unit"))
    monkeypatch.setattr(pdf._tdf, "_ensure_cut", lambda *a, **k: (True, "unit"))
    monkeypatch.setattr(pdf._tdf, "parse_cut_ports",
                        lambda *a: ("core", [("a", "")], [("p", ""), ("q", "")], [("_392_", "d", "q")]))
    monkeypatch.setattr(pdf, "_run_opensta_paths", lambda *a, **k: (True, report, "unit"))
    calls = []

    def run_sat(*args, **kwargs):
        calls.append(args)
        return 0, ("VIBEICPDF 0 nr\nSAT proof finished - model found: FAIL!\n"
                   "VIBEICPDF 0 r\nSAT proof finished - model found: FAIL!\n"
                   "VIBEICPDF 1 nr\nSAT proof finished - model found: FAIL!\n"
                   "VIBEICPDF 1 r\nSAT proof finished - model found: FAIL!\n"), ""

    monkeypatch.setattr(pdf._tdf, "_run_in_docker", run_sat)
    rc, result = pdf.run_pdf_atpg(tmp_path, "netlist.v", "cut.v", "flat.v", "netlist.v",
        "clock.sdc", "routed.spef", "cells.lib", "core", "clk", None, 0, 80, .3, None)
    assert (rc, result["verdict"]) == ((2, "NOT_MEASURED") if truncated else (0, "PASS"))
    assert len(calls) == int(not truncated)


@pytest.mark.parametrize("decls,endpoint,rc,verdict,sat_runs", [
    (["output \\z[3] ;", "output [3:2] z;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output [2:0] \\z.b ;", "output \\z.b[1] ;"], "z.b[1]", 2, "NOT_MEASURED", 0),
    (["output \\z[3] ;", "inout [3:2] z;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["inout [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output [11:4] z;", "output \\z[9] ;"], "z[9]", 2, "NOT_MEASURED", 0),
    (["output [3:2] z;", "output \\z[9] ;"], "z[9]", 0, "PASS", 1),
    (["output \\z[03] ;", "output [3:2] z;"], "z[03]", 0, "PASS", 1),
    (["output \\z[03] ;", "output [3:2] z;"], "z[3]", 0, "PASS", 1),
    (["output \\z[3] ;"], "z[3]", 0, "PASS", 1),
    (["output [4:1] z;"], "z[3]", 0, "PASS", 1),
    (["output [1:4] z;", "output \\z[9] ;"], "z[3]", 0, "PASS", 1),
    (["output signed [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output \\z[3] ;", "output signed [3:2] z;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output reg [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output wire [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output [W-1:0] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
    (["output signed [3:2] z;", "output \\z[9] ;"], "z[9]", 2, "NOT_MEASURED", 0),
    (["(* keep *) output [3:2] z;", "output \\z[3] ;"], "z[3]", 2, "NOT_MEASURED", 0),
])
def test_pdf_endpoint_name_shared_by_two_declared_bits_is_not_measured(tmp_path, monkeypatch, decls, endpoint, rc, verdict, sat_runs):
    from test_path_delay_fault_atpg import STA_RPT

    report = STA_RPT.split("Startpoint: _419_", 1)[0]
    report = report.replace("Endpoint: p (", f"Endpoint: {endpoint} (").replace("^ p (out)", f"^ {endpoint} (out)")
    flat = ("module core(a, _392_, \\_392_.d );\n  input a;\n  input _392_;\n  output \\_392_.d ;\n"
            + "\n".join(decls) + "\nendmodule\n")
    for name in ("netlist.v", "clock.sdc", "routed.spef"):
        (tmp_path / name).write_text("create_clock -period 20 [get_ports clk]\n")
    (tmp_path / "flat.v").write_text(flat)
    monkeypatch.setattr(pdf._tdf, "_selected_sequential_cells", lambda *a, **k: (None, "unit"))
    monkeypatch.setattr(pdf._tdf, "_ensure_cut", lambda *a, **k: (True, "unit"))
    monkeypatch.setattr(pdf, "_run_opensta_paths", lambda *a, **k: (True, report, "unit"))
    calls = []

    def run_sat(*args, **kwargs):
        calls.append(args)
        return 0, ("VIBEICPDF 0 nr\nSAT proof finished - model found: FAIL!\n"
                   "VIBEICPDF 0 r\nSAT proof finished - model found: FAIL!\n"), ""

    monkeypatch.setattr(pdf._tdf, "_run_in_docker", run_sat)
    got, result = pdf.run_pdf_atpg(tmp_path, "netlist.v", "cut.v", "flat.v", "netlist.v",
        "clock.sdc", "routed.spef", "cells.lib", "core", "clk", None, 0, 80, .3, None)
    assert (got, result["verdict"], len(calls)) == (rc, verdict, sat_runs)
    if rc:
        assert result["unresolved_endpoints"] == [endpoint] and "path_records" not in result


def test_refused_path_delay_attempt_does_not_leave_a_grade_for_small_delay(tmp_path, monkeypatch):
    import flow_atpg
    import sdd_atpg_run

    previous = tmp_path / "reports/phase2/dft/path_delay_coverage.json"
    previous.parent.mkdir(parents=True)
    previous.write_text('{"verdict": "PASS", "pdf_sensitised_coverage_pct": 100}')
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *a: [])
    path_result = flow_atpg.path_delay(tmp_path, tmp_path / "path_attempt", state={}, config={})
    assert not path_result["ran"]

    monkeypatch.setattr(sdd_atpg_run, "run_sdd_atpg",
                        lambda *a: pytest.fail("Small-delay ATPG consumed the earlier path report"))
    sdd_result = flow_atpg.small_delay(tmp_path, tmp_path / "sdd_attempt",
                                      config={"CLOCK_PORT": "clk", "DESIGN_NAME": "core"})
    assert not sdd_result["ran"]
