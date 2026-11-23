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
    from sdf_timing_limits import native_timing_reconciliation

    path = "/work/normalized.sdf"
    _, ledger = normalize(deck(SETUP + "\n" + HOLD + "\n" + WIDTH))
    setup, hold, width = [row["line"] for row in ledger["timing_checks"]]
    compiled = [f"VIBEIC_TCHK_BUILT 0x{i}" for i in range(1, 5)]
    updates = [f"VIBEIC_TCHK_ANNOTATED 0x{i} {path}:{line}" for i, line in enumerate((setup, hold, width, width), 1)]
    result, _ = native_timing_reconciliation("\n".join(compiled + updates), path, "MINIMUM", ledger, skipped=0)
    assert result == {"original_applied": 3, "zeroed_applied": 1, "retained": 0, "skipped": 0, "unmatched_lines": []}
    partial, _ = native_timing_reconciliation("\n".join(compiled + updates[:-1]), path, "MINIMUM", ledger, skipped=0)
    assert partial["retained"] == 1
    assert partial["unmatched_lines"] == []
    for bad in (compiled + updates + updates[:1], compiled[1:] + updates,
                compiled + [update.replace("normalized.sdf", "foreign.sdf") for update in updates]):
        with pytest.raises(ValueError):
            native_timing_reconciliation("\n".join(bad), path, "MINIMUM", ledger, skipped=0)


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
    (owner / "state_out.json").write_text(json.dumps({"nl": str(netlist), "sdf": {corner: str(sdf)}}))
    result = {"name": "sta", "tool_ran": True, "tool_exit_code": 0, "reports": [str(sdf), str(log)]}
    (owner / "result.json").write_text(json.dumps(result))
    output = tmp_path / "run" / "chip__nom_tt.sdf"
    kwargs = dict(top="chip", cells={FAMILY + "__dffq_1"}, corner=corner, mtm="TYPICAL",
                  project=project, netlist=netlist)
    with pytest.raises(ValueError, match="no TYPICAL"):
        native.prepare_sdf_annotation(sdf, output, {}, **kwargs)
    assert not output.exists()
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
            "VIBEIC_TCHK_BUILT 0x1\nVIBEIC_TCHK_BUILT 0x2\nVIBEIC_TCHK_BUILT 0x3\n"
            f"SDF INFO: {path}:{hold}: HOLD D -> CLK limit 0\n"
            f"SDF INFO: {path}:{width}: WIDTH CLK limit 40\n"
            f"SDF INFO: {path}:{width}: WIDTH CLK limit 40\n"
            f"VIBEIC_TCHK_ANNOTATED 0x1 {path}:{hold}\n"
            f"VIBEIC_TCHK_ANNOTATED 0x2 {path}:{width}\n"
            f"VIBEIC_TCHK_ANNOTATED 0x3 {path}:{width}\n"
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
                      transcript + "VIBEIC_TCHK_BUILT 0x4\n",
                      transcript.replace("limit 0", "limit NaN"),
                      transcript.replace("limit 40", "limit 9"),
                      transcript.replace(str(sdf), str(sdf.with_name("foreign.sdf"))),
                      transcript.replace("VIBEIC_TCHK_BUILT 0x3\n", "")
                                .replace(f"VIBEIC_TCHK_ANNOTATED 0x3 {sdf}:{width}\n", "")
                                .replace(f"SDF INFO: {sdf}:{width}: WIDTH CLK limit 40\n", "", 1)):
        assert native.sdf_split_annotation_issue(sdf, "TYPICAL", malformed, inventory, binding)

    # The sidecar is a report of the writer's in-memory reconciliation.
    sdf.with_suffix(".timing.json").write_text("{}")
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", transcript, inventory, binding)
