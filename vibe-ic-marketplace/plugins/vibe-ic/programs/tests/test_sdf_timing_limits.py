import hashlib

import pytest

from sdf_timing_limits import normalize_gf180_sdf


FAMILY = "gf180mcu_fd_sc_mcu7t5v0"
SETUP = "(SETUP (COND ENABLE === 1'b1 (posedge D)) (posedge CLK) (0.080:0.081:0.082))"
HOLD = "(HOLD (COND ENABLE === 1'b1 (posedge D)) (posedge CLK) (-0.020::+0.040))"
WIDTH = "(WIDTH (posedge CLK) (0.040:0.041:0.042))"


def deck(records):
    return (f'(DELAYFILE (DESIGN "chip")\n (CELL (CELLTYPE "{FAMILY}__dffq_1") '
            f'(INSTANCE block/u\\(0\\))\n /* preserve (HOLD fake) */\n'
            f' (TIMINGCHECK\n{records}\n)))\n')


def normalize(source):
    return normalize_gf180_sdf(source, design="chip", family=FAMILY, corner="nom_tt")


def test_zeroes_only_negative_components_and_preserves_setup_and_other_records():
    source = deck("\n".join((SETUP, HOLD, WIDTH)))
    updated, report = normalize(source)
    assert updated == source.replace("-0.020", "0")
    assert report["original_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert report["normalized_sha256"] == hashlib.sha256(updated.encode()).hexdigest()
    assert [r["kind"] for r in report["timing_checks"]] == ["SETUP", "HOLD", "WIDTH"]
    assert report["changes"] == [{
        "line": 6, "instance": r"block/u\(0\)", "celltype": FAMILY + "__dffq_1",
        "kind": "HOLD", "events": ("(COND ENABLE === 1'b1 (posedge D))", "(posedge CLK)"),
        "component": 0, "original": "(-0.020::+0.040)", "value": "-0.020", "corner": "nom_tt",
    }]


def test_other_split_limits_and_pulse_checks_preserve_the_edit_boundary():
    records = "\n".join((
        "(SETUP D CLK (-1:2:-3))",
        "(RECOVERY NR CLK (-4))",
        "(REMOVAL NR CLK (1:-5:2))",
        "(WIDTH (posedge CLK) (-6))",
        "(PERIOD (posedge CLK) (-7))",
    ))
    source = deck(records)
    normalized, ledger = normalize(source)
    assert normalized == deck(
        records.replace("(-1:2:-3)", "(0:2:0)").replace("(-4)", "(0)").replace("(1:-5:2)", "(1:0:2)")
    )
    assert [(change["kind"], change["component"], change["value"]) for change in ledger["changes"]] == [
        ("SETUP", 0, "-1"), ("SETUP", 2, "-3"), ("RECOVERY", 0, "-4"), ("REMOVAL", 1, "-5"),
    ]


@pytest.mark.parametrize("source", [
    "",
    deck(""),
    deck(SETUP + "\n" + HOLD)[:-3],
    deck(HOLD.replace("-0.020", "NaN")),
    deck(HOLD.replace("-0.020", "1e999")),
    deck(HOLD + " " + HOLD.replace("posedge D", "posedge  D")),
    deck(HOLD).replace('(DESIGN "chip")', '(DESIGN "another_chip")'),
    deck(HOLD).replace(FAMILY, "sky130_fd_sc_hd"),
    deck(HOLD).replace("(INSTANCE block/u\\(0\\))", "(INSTANCE *)"),
    deck(HOLD).replace("(INSTANCE block/u\\(0\\))", "(INSTANCE (nested))"),
    deck(HOLD).replace("(INSTANCE block/u\\(0\\))", '(INSTANCE "quoted")'),
    deck(HOLD).replace("(HOLD", "(SETUPHOLD"),
])
def test_rejects_unqualified_or_damaged_timing_decks(source):
    with pytest.raises(ValueError):
        normalize(source)


def test_icarus_split_binding_targets_exact_native_instance():
    from sdf_timing_limits import verify_native_split_bindings

    path = "/work/original.sdf"
    _, ledger = normalize(deck(HOLD))
    item = ledger["changes"][0]
    ledger["changes"][0] = {**item, "instance": "u"}
    error = f"SDF ERROR: {path}:{item['line']}: negative HOLD limit on standalone HOLD in tb.dut.u; using zero."
    verify_native_split_bindings(error, path, "MINIMUM", ledger, scope_root="tb.dut")
    for bad in ("", error[:-2], error + "\n" + error, error.replace(".u;", ".other;"),
                error.replace("tb.dut.u", "tb.dut.other.u"),
                error.replace("original.sdf", "stale.sdf"), error.replace("standalone HOLD", "combined SETUPHOLD")):
        with pytest.raises(ValueError):
            verify_native_split_bindings(bad, path, "MINIMUM", ledger, scope_root="tb.dut")


def test_native_reconciliation_counts_each_width_object_with_its_limit():
    from sdf_timing_limits import native_timing_census

    summary = "TCHK SUMMARY: built=4 executed=2 retained=1"
    assert native_timing_census(summary) == (4, 2, 1)
    for bad in ("", summary[:-1], summary + "\n" + summary, summary.replace("4", "0"),
                summary.replace("retained=1", "retained=5"),
                summary.replace("executed=2", "executed=NaN")):
        with pytest.raises(ValueError):
            native_timing_census(bad)


def test_mixed_sdf_preserves_unrelated_positive_timing_checks():
    mixed = deck(HOLD).rstrip()[:-1] + '(CELL (CELLTYPE "macro") (INSTANCE m) (TIMINGCHECK (HOLD D CLK (8)))))\n'
    normalized, _ = normalize_gf180_sdf(mixed, design="chip", family=FAMILY, corner="nom", allow_foreign=True)
    assert "(HOLD D CLK (8))" in normalized
    with pytest.raises(ValueError, match="Negative standalone timing limit in non-GF180"):
        normalize_gf180_sdf(mixed.replace("CLK (8)", "CLK (-8)"), design="chip",
                            family=FAMILY, corner="nom", allow_foreign=True)


def test_preparation_requires_routed_state_and_valid_original_mtm(tmp_path):
    import json
    import os
    from time import ctime

    import sdf_gate_sim as native

    corner = "nom_tt"
    project = tmp_path / "project"
    owner = project / "steps" / "sta"
    owner.mkdir(parents=True)
    netlist = owner / "chip.v"
    sdf = owner / "chip__nom_tt.sdf"
    log = sdf.with_name("sta.log")
    log.write_text("OpenSTA 3.2.0")
    header = f'(DELAYFILE (DESIGN "chip")\n (DATE "{ctime(log.stat().st_mtime)}")'
    source = deck(HOLD).replace('(DELAYFILE (DESIGN "chip")', header)
    sdf.write_text(source.replace("(-0.020::+0.040)", "(-1::-3)"))
    state_path = owner / "state_out.json"
    state = {"nl": str(netlist), "sdf": {corner: str(sdf)}}
    state_path.write_text(json.dumps(state))
    result = {"name": "sta", "tool_ran": True, "tool_exit_code": 0, "reports": [str(sdf), str(log)]}
    (owner / "result.json").write_text(json.dumps(result))
    output = tmp_path / "run" / "chip__nom_tt.sdf"
    kwargs = dict(top="chip", cells={FAMILY + "__dffq_1"}, corner=corner, mtm="TYPICAL",
                  project=project, netlist=netlist)
    with pytest.raises(ValueError, match="no TYPICAL"):
        native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    assert not output.exists()
    sdf.write_text(source.replace("(-0.020::+0.040)", "(-1:-2:-3)"))
    state["metrics"] = {f"timing__setup_r2r__ws__corner:{corner}": float("inf")}
    state_path.write_text(json.dumps(state))
    native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    assert output.is_file()
    output.unlink()
    for token in ("NaN", "Infinity", "-Infinity"):
        number = json.loads(token)
        for damaged_metrics in (number, [number]):
            state_path.write_text(json.dumps({**state, "metrics": damaged_metrics}))
            with pytest.raises(ValueError, match="No current producer"):
                native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
            assert not output.exists()
    state_path.write_text(json.dumps({**state, "nl": float("inf")}))
    with pytest.raises(ValueError, match="No current producer"):
        native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    state_path.write_text(json.dumps(state))
    older_header = header.replace(ctime(log.stat().st_mtime), ctime(log.stat().st_mtime - 60))
    sdf.write_text(source.replace(header, older_header).replace("(-0.020::+0.040)", "(-1:-2:-3)"))
    earlier = log.stat().st_mtime - 60
    os.utime(sdf, (earlier, earlier))
    with pytest.raises(ValueError, match="current corner STA invocation"):
        native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    result["reports"] = []
    (owner / "result.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="does not publish"):
        native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    assert not output.exists()


def test_sdf_written_between_clock_report_and_timing_model(tmp_path):
    import json
    import os
    from time import ctime

    import sdf_gate_sim as native

    step = tmp_path / "steps" / "sta"
    corner = step / "openroad_stapostpnr" / "nom_tt"
    corner.mkdir(parents=True)
    sdf, log, clock = (corner / f for f in ("chip__nom_tt.sdf", "sta.log", "clock.rpt"))
    state_in = corner.parent / "state_in.json"
    state = {"nl": "chip.v", "sdf": {"nom_tt": str(sdf)}}
    (step / "state_out.json").write_text(json.dumps(state))
    reports = [str(p) for p in (sdf, log, clock, state_in)]
    result = {"name": "sta", "tool_ran": True, "tool_exit_code": 0, "reports": reports}
    (step / "result.json").write_text(json.dumps(result))
    state_in.write_text('{"nl": "chip.v"}')
    clock.write_text("clk period_min = 17.86 fmax = 55.99\n")
    report = "%OL_CREATE_REPORT clock.rpt\n" + clock.read_text() + "%OL_END_REPORT\n"
    write_sdf = "Writing SDF files for all corners…\n"
    model = "Writing timing models for the nom_tt corner to ./chip__nom_tt.lib…\n"
    log.write_text(report + write_sdf + model)
    stamp = int(log.stat().st_mtime)
    for p, offset in ((state_in, -10), (clock, -1.1), (log, 0.13)):
        os.utime(p, (stamp + offset,) * 2)

    def prepare(date, modified):
        source = deck(HOLD).replace("(CELL ", f'(DATE "{ctime(stamp + date)}")\n (CELL ', 1)
        sdf.write_text(source)
        os.utime(sdf, (stamp + modified,) * 2)
        native.prepare_sdf_annotation(sdf, tmp_path / "run" / sdf.name, {}, top="chip",
            cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="MAXIMUM", project=tmp_path, netlist="chip.v")

    prepare(-1.09, -1.05)
    for incomplete in (report, report + write_sdf, report + model + write_sdf,
                       report + write_sdf + model.split("./")[0],
                       report + write_sdf + model.replace("nom_tt", "min_ff", 1)):
        log.write_text(incomplete)
        os.utime(log, (stamp + 0.13,) * 2)
        with pytest.raises(ValueError, match="current corner STA invocation"):
            prepare(-1.09, -1.05)
        prepare(0, 0)  # The original log-only interval does not need the earlier bound.
    log.write_text(report + write_sdf + model)
    os.utime(log, (stamp + 0.13,) * 2)
    for damaged, size in ((clock, 1), (state_in, 0)):
        saved, times = damaged.read_bytes(), damaged.stat()
        os.truncate(damaged, size)
        os.utime(damaged, ns=(times.st_atime_ns, times.st_mtime_ns))
        with pytest.raises(ValueError, match="current corner STA invocation"):
            prepare(-1.09, -1.05)
        damaged.write_bytes(saved)
        os.utime(damaged, ns=(times.st_atime_ns, times.st_mtime_ns))
    for date, modified in ((-60, -1.05), (-1.09, -60), (60, -1.05), (-1.09, 60)):
        with pytest.raises(ValueError, match="current corner STA invocation"):
            prepare(date, modified)
    for bad in ("{", json.dumps({**result, "reports": []}), json.dumps({**result, "reports": reports[:-1]})):
        (step / "result.json").write_text(bad)
        with pytest.raises(ValueError, match="No current producer"):
            prepare(-1.09, -1.05)
    (step / "result.json").write_text(json.dumps(result))
    # A previous run's clock report and deck must not establish a new window.
    os.utime(clock, (stamp - 61,) * 2)
    with pytest.raises(ValueError, match="current corner STA invocation"):
        prepare(-60, -60)
    clock.rename(corner / "previous.rpt")
    with pytest.raises(ValueError, match="current corner STA invocation"):
        prepare(-1.09, -1.05)


def test_prepared_deck_requires_actual_bindings_and_object_population(tmp_path):
    from types import SimpleNamespace
    import sdf_gate_sim as native

    name = "chip__nom_tt.sdf"
    raw = tmp_path / name
    raw.write_text(deck(HOLD.replace("(-0.020::+0.040)", "(-1:-2:-3)") + "\n" + WIDTH))
    sdf, inventory = native.prepare_sdf_annotation(raw, tmp_path / "run" / name, {}, top="chip",
        cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="TYPICAL")
    hold, width = [row["line"] for row in inventory["timing_checks"]]
    signed = sdf.with_suffix(".signed.sdf")

    def log(path):
        return (
            "TCHK SUMMARY: built=3 executed=1 retained=0\n"
            f"SDF INFO: {path}:{hold}: HOLD D -> CLK limit 0\n"
            f"SDF INFO: {path}:{width}: WIDTH CLK limit 40\n"
            f"SDF INFO: {path}:{width}: WIDTH CLK limit 40\n"
        )

    config_warning = ("SDF WARNING: /work/annotated_tb.v:11: "
                      "$sdf_annotate ignores the config_file and log_file arguments.\n")
    original_result = (config_warning + log(signed) + f"SDF ERROR: {signed}:{hold}: negative HOLD limit on standalone HOLD "
                       "in tb.dut.block.u(0); using zero.\nFLOW_SDF_ANNOTATION_COMPLETE\n")

    def probe(text):
        return native.sdf_split_binding(
            lambda argv: SimpleNamespace(returncode=0, stdout=text, stderr=""),
            sdf, "TYPICAL", inventory, vvp="vvp", binary=tmp_path / "sim.vvp", scope_root="tb.dut")

    issue, binding = probe(original_result)
    assert not issue
    for wrong in ("", original_result + config_warning,
                  original_result + "SDF WARNING: unexpected annotation warning\n",
                  original_result.replace("block.u", "block.x"),
                  original_result.replace("standalone HOLD", "combined SETUPHOLD"),
                  original_result + original_result):
        assert probe(wrong)[0]

    transcript = log(sdf)
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", transcript, inventory, binding)
    for malformed in ("", transcript[:-2], transcript + transcript,
                      transcript.replace("built=3", "built=4"),
                      transcript.replace("retained=0", "retained=1"),
                      transcript.replace("limit 0", "limit NaN"),
                      transcript.replace("limit 40", "limit 9"),
                      transcript.replace(str(sdf), str(sdf.with_name("foreign.sdf"))),
                      transcript.replace("built=3", "built=2")
                                .replace(f"SDF INFO: {sdf}:{width}: WIDTH CLK limit 40\n", "", 1)):
        assert native.sdf_split_annotation_issue(sdf, "TYPICAL", malformed, inventory, binding)

    scoped = " ($hold in tb.dut.block.u(0))"
    signed_info = original_result.replace("limit 0", "negative HOLD set to zero" + scoped)
    prepared_info = transcript.replace("limit 0", "requested limit 0" + scoped)
    issue, scoped_binding = probe(signed_info)
    assert not issue and scoped_binding == binding
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", prepared_info, inventory, scoped_binding)
    for wrong in (signed_info.replace("$hold", "$setup"), signed_info.replace("negative HOLD set", "negative SETUP set"),
                  signed_info.replace("set to zero", "set to one")):
        assert probe(wrong)[0]
    for wrong in (prepared_info.replace("limit 0", "limit 1"),
                  prepared_info.replace("requested limit 0", "negative HOLD set to zero"),
                  prepared_info.replace("$hold", "$setup")):
        assert native.sdf_split_annotation_issue(sdf, "TYPICAL", wrong, inventory, scoped_binding)

    # The sidecar is a report of the writer's in-memory reconciliation.
    sdf.with_suffix(".timing.json").write_text("{}")
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", transcript, inventory, binding)


def test_positive_only_deck_still_reconciles_a_missing_native_hold(tmp_path):
    import sdf_gate_sim as native

    raw = tmp_path / "chip__nom_tt.sdf"
    raw.write_text(deck(SETUP))
    output, inventory = native.prepare_sdf_annotation(
        raw, tmp_path / "run" / raw.name, {}, top="chip",
        cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="TYPICAL")
    assert not inventory["changes"]
    line = inventory["timing_checks"][0]["line"]
    transcript = (f"SDF INFO: {output}:{line}: SETUP D -> CLK limit 30\n"
                  "TCHK SUMMARY: built=2 executed=1 retained=1")
    row = {}
    issue = native.sdf_split_annotation_issue(output, "TYPICAL", transcript, inventory, None, row=row)
    assert "Incomplete native timing-check reconciliation" in issue
    assert row["sdf_timing_reconciliation"]["retained"] == 1
    assert not native.sdf_split_annotation_issue(
        output, "TYPICAL", transcript.replace("built=2", "built=1").replace("retained=1", "retained=0"),
        inventory, None)


def test_edgeless_check_binds_each_compiled_edge_once(tmp_path):
    import sdf_gate_sim as native

    # OpenSTA's record for a tied-off spare flop: equal rise/fall limits, no edge on D.
    raw = tmp_path / "chip__nom_tt.sdf"
    raw.write_text(deck("(SETUP D (posedge CLK) (0.000:0.000:0.000))\n" + SETUP))
    output, inventory = native.prepare_sdf_annotation(
        raw, tmp_path / "run" / raw.name, {}, top="chip",
        cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="TYPICAL")
    edgeless, edged = [row["line"] for row in inventory["timing_checks"]]
    transcript = (f"SDF INFO: {output}:{edgeless}: SETUP D -> CLK limit 0\n" * 2
                  + f"SDF INFO: {output}:{edged}: SETUP D -> CLK limit 0.081\n"
                  + "TCHK SUMMARY: built=3 executed=3 retained=0")
    assert not native.sdf_split_annotation_issue(output, "TYPICAL", transcript, inventory, None)
    # A record with an edge on both ports still names exactly one compiled check.
    doubled = (transcript.replace("built=3 executed=3", "built=4 executed=4")
               + f"\nSDF INFO: {output}:{edged}: SETUP D -> CLK limit 0.081")
    assert "Duplicate Icarus SETUP update" in native.sdf_split_annotation_issue(
        output, "TYPICAL", doubled, inventory, None)
    # Each compiled check still needs its own update.
    assert native.sdf_split_annotation_issue(
        output, "TYPICAL", transcript.replace("built=3 executed=3", "built=4 executed=4"), inventory, None)


def test_unselected_negative_component_requires_native_split_binding(tmp_path):
    from types import SimpleNamespace

    import sdf_gate_sim as native

    raw = tmp_path / "chip__nom_tt.sdf"
    raw.write_text(deck(HOLD.replace("(-0.020::+0.040)", "(-1:5:5)")))
    output, inventory = native.prepare_sdf_annotation(
        raw, tmp_path / "run" / raw.name, {}, top="chip",
        cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="TYPICAL")
    path = output.with_suffix(".split-probe.sdf")
    line = inventory["timing_checks"][0]["line"]

    def run(argv, standalone):
        assert f"+FLOW_SDF={path}" in argv and "(-1:-1:-1)" in path.read_text()
        message = (f"SDF ERROR: {path}:{line}: negative HOLD limit on standalone HOLD "
                   "in tb.dut.block.u(0); using zero.\n") if standalone else ""
        return SimpleNamespace(returncode=0, stdout=(
            message + f"SDF INFO: {path}:{line}: HOLD D -> CLK limit 0\n"
            "FLOW_SDF_ANNOTATION_COMPLETE\nTCHK SUMMARY: built=1 executed=0 retained=0\n"), stderr="")

    for standalone in (False, True):
        issue, binding = native.sdf_split_binding(
            lambda argv: run(argv, standalone), output, "TYPICAL", inventory,
            vvp="vvp", binary="run.vvp", scope_root="tb.dut")
        if not standalone:
            assert "Missing or duplicated native standalone bindings" in issue
        else:
            assert not issue
            assert not native.sdf_split_annotation_issue(
                output, "TYPICAL", f"SDF INFO: {output}:{line}: HOLD D -> CLK limit 5\n"
                "TCHK SUMMARY: built=1 executed=1 retained=0", inventory, binding)


def test_native_signed_window_dispositions():
    from sdf_timing_limits import timing_violation_dispositions

    setup = "(SETUP (posedge D) (posedge CLK) (80:80:80))"
    hold = "(HOLD (posedge D) (posedge CLK) (-20:-20:-20))"
    _, inventory = normalize(deck(setup + "\n" + hold))
    lines = [
        f"Timing violation: $setup at 1000 (module units), interval={interval} limit=80, model.v:20, scope=tb.block.u(0)"
        for interval in (50, 10)
    ]
    lines.append("Timing violation: $setup at model.v:20, scope=tb.block.u(0)")
    result = timing_violation_dispositions("\n".join(lines), "TYPICAL", inventory)
    assert [item["disposition"] for item in result] == [
        "original-window violation", "added-window violation, check endpoint timing margin",
        "zeroed arc, window not determined",
    ]
    assert all(item["sidecar_arc"]["kind"] == "HOLD" for item in result)


@pytest.mark.parametrize(("header", "wrong"), [
    ('(VOLTAGE 5.000::5.000)', '(VOLTAGE 4.500::4.500)'),
    ('(TEMPERATURE 25.000::25.000)', '(TEMPERATURE NaN::125.000)'),
    ('(PROCESS "1.000::1.000")', '(PROCESS "1.000::1.100")'),
])
def test_sdf_header_uses_opensta_corner_operating_point(tmp_path, header, wrong):
    from sdf_timing_limits import check_sdf_operating_point

    liberty = tmp_path / "tt.lib"
    liberty.write_text("library (tt) {\n  default_operating_conditions : tt;\n"
                       "  operating_conditions (tt) {\n    process : 1.0;\n    voltage : 5.0;\n"
                       "    temperature : 25.0;\n  }\n}\n")
    log = tmp_path / "sta.log"
    log.write_text(f"Reading cell library for the 'nom_tt' corner at '{liberty}'…\n")
    check_sdf_operating_point(f"(DELAYFILE {header})", "nom_tt", log)
    for damage in (wrong, header + " " + header):
        with pytest.raises(ValueError):
            check_sdf_operating_point(f"(DELAYFILE {damage})", "nom_tt", log)
