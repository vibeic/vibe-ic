"""Step 73 small-delay grade from fault shards graded in separate jobs (sdd_shards)."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flow_atpg  # noqa: E402
import production_test_fault_grade as grader  # noqa: E402
import sdd_shards  # noqa: E402
from sdd_shards import SddShards  # noqa: E402


def test_environment_selects_and_validates_the_shard_directory(tmp_path, monkeypatch):
    import flow_native_adapters

    monkeypatch.delenv("VIBEIC_SDD_SHARDS", raising=False)
    monkeypatch.delenv("VIBEIC_SDD_SHARD_SPANS", raising=False)
    assert SddShards.from_environment() is None
    monkeypatch.setenv("VIBEIC_SDD_SHARDS", "relative/dir")
    with pytest.raises(ValueError, match="absolute"):
        SddShards.from_environment()
    monkeypatch.setenv("VIBEIC_SDD_SHARDS", str(tmp_path))
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **_: 6)
    assert SddShards.from_environment().spans == 6  # the unsharded grade's own span count
    monkeypatch.setenv("VIBEIC_SDD_SHARD_SPANS", "780")
    assert SddShards.from_environment().spans == 780
    for bad in ("0", "-3", "x"):
        monkeypatch.setenv("VIBEIC_SDD_SHARD_SPANS", bad)
        with pytest.raises(ValueError, match="positive span count"):
            SddShards.from_environment()
    monkeypatch.setenv("VIBEIC_SDD_SHARD_SPANS", "780")
    monkeypatch.delenv(sdd_shards.SCREEN_INPUT, raising=False)
    assert SddShards.from_environment().screen is True  # the static screen is on by default
    monkeypatch.setenv(sdd_shards.SCREEN_INPUT, "off")
    assert SddShards.from_environment().screen is False
    monkeypatch.setenv(sdd_shards.SCREEN_INPUT, "false")
    with pytest.raises(ValueError, match="must be on or off"):
        SddShards.from_environment()


def test_screen_off_refuses_a_directory_prepared_with_the_screen(tmp_path):
    """VIBEIC_SDD_SHARD_SCREEN=off is the way out of a floor the screen missed; it cannot merge
    a plan whose screened or held faults were never simulated."""
    root = tmp_path / "prep"
    grade = _fake_plan(root)
    for name in sdd_shards.PREPARED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    netlist, sdf = tmp_path / "chip.nl.v", tmp_path / "chip.sdf"
    netlist.write_text("module chip; endmodule\n")
    sdf.write_text("(DELAYFILE)\n")
    plan = json.loads((grade / "fault_shards.json").read_text())
    monitored = grader.book_not_excited(dict(plan["report"]), [1], source="monitored fault-free control")
    for report, refused in ((plan["report"], False), (monitored, False),
                            ({**plan["report"], "sta_screened_fault_ids": [2, 3]}, True),
                            (grader.book_not_excited(json.loads(json.dumps(monitored)), [0], source=grader.HELD_SOURCE), True)):
        (grade / "fault_shards.json").write_text(json.dumps({**plan, "report": report}))
        SddShards(root).seal(netlist, sdf)
        SddShards(root).check(netlist, sdf)
        if refused:
            with pytest.raises(ValueError, match="prepared with the static screen on"):
                SddShards(root, screen=False).check(netlist, sdf)
        else:
            SddShards(root, screen=False).check(netlist, sdf)


def test_attach_refuses_an_unfinished_preparation(tmp_path):
    root = tmp_path / "shards"
    (root / "atpg").mkdir(parents=True)
    with pytest.raises(ValueError, match="no prepared plan"):
        SddShards(root).attach(tmp_path / "transition")
    fresh = SddShards(tmp_path / "fresh")
    fresh.attach(tmp_path / "work_transition")
    assert (tmp_path / "work_transition").resolve() == (tmp_path / "fresh").resolve()


def _fake_plan(root, spans=((0, 1), (2, 3))):
    """A prepared serial plan of four faults with its control log, sealed by content."""
    grade = root / sdd_shards.GRADE
    grade.mkdir(parents=True)
    files = []
    for name in ("grade.vvp", "events.hex", "events.waits", "fault_row_times.bin"):
        (grade / name).write_text(name)
        files.append(str(grade / name))
    (grade / "vvp_-1_-1.log").write_text("FAULT_RANGE -1 -1 2 9\nFAULT_GRADE -1 0 0 0 0 9 0\n")
    plan = {"files": files, "bench": {"binary": files[0], "prefix": "vvp", "finish": "x"},
            "plusargs": [], "spans": [list(span) for span in spans],
            "report": {"faults": 4, "model": "transition"}, "sites": ["a", "b"],
            "facts": {"rows": 9, "preload_cycles": 0, "readback_strobes": 0, "row_checks": None},
            "crashes": [], "simulator": "Icarus test",
            "digests": {path: grader._file_digest(path) for path in files},
            "controls": {"vvp_-1_-1.log": grader._file_digest(grade / "vvp_-1_-1.log")}}
    (grade / "fault_shards.json").write_text(json.dumps(plan))
    return grade


def _shard(path, grade, *spans, binding=None, records=None):
    items = [{"span": list(span), "exit": 0, "crashes": [], "walk": [],
              "header": f"FAULT_RANGE {span[0]} {span[1]} 2 9",
              "records": [f"FAULT_GRADE {fault} 1 1 0 3 9 1" for fault in range(span[0], span[1] + 1)]
              if records is None else records}
             for span in spans]
    path.write_text(json.dumps({"binding": grader.shard_binding(grade) if binding is None else binding,
                                "spans": items}))
    return path


def test_merge_refuses_and_names_each_bad_shard(tmp_path):
    grade = _fake_plan(tmp_path / "prep")
    first = _shard(tmp_path / "a.json", grade, (0, 1))
    second = _shard(tmp_path / "b.json", grade, (2, 3))

    def refused(*paths):
        result = grader.merge_fault_shards(grade, paths)
        assert result["status"] == "NOT_MEASURED"
        return result["detail"]

    detail = refused(first)
    assert detail.startswith("Missing Icarus fault spans: 1 of 2") and "[2, 3]" in detail
    detail = refused(first, second, _shard(tmp_path / "c.json", grade, (2, 3)))
    assert "duplicate" in detail and "[2, 3]" in detail and "c.json" in detail and "b.json" in detail
    detail = refused(first, _shard(tmp_path / "d.json", grade, (1, 3)))
    assert "overlapping" in detail and "[1, 3]" in detail and "d.json" in detail
    detail = refused(first, _shard(tmp_path / "e.json", grade, (2, 3), binding="0" * 64))
    assert detail.startswith("Foreign Icarus fault shard") and "e.json" in detail
    unbound = tmp_path / "f.json"
    unbound.write_text(json.dumps({"spans": json.loads(second.read_text())["spans"]}))
    assert "Foreign" in refused(first, unbound) and "f.json" in refused(first, unbound)
    short = _shard(tmp_path / "g.json", grade, (2, 3), records=["FAULT_GRADE 2 1 1 0 3 9 1"])
    detail = refused(first, short)
    assert "incomplete" in detail and "[2, 3]" in detail and "g.json" in detail and "1 of 2 records" in detail
    cut = tmp_path / "h.json"
    cut.write_text(second.read_text()[:40])
    assert "truncated" in refused(first, cut) and "h.json" in refused(first, cut)
    headerless = json.loads(second.read_text())
    headerless["spans"][0]["header"] = ""
    (tmp_path / "i.json").write_text(json.dumps(headerless))
    detail = refused(first, tmp_path / "i.json")
    assert "fault range" in detail and "[2, 3]" in detail and "i.json" in detail


def test_merge_refuses_a_prepared_bundle_that_changed_or_has_no_digests(tmp_path):
    grade = _fake_plan(tmp_path / "prep")
    shards = [_shard(tmp_path / "a.json", grade, (0, 1)), _shard(tmp_path / "b.json", grade, (2, 3))]
    table = grade / "events.hex"
    table.write_text("changed")
    detail = grader.merge_fault_shards(grade, shards)["detail"]
    assert detail.startswith(f"Prepared file {table} is missing or differs")
    table.write_text("events.hex")
    (grade / "vvp_-1_-1.log").write_text("FAULT_RANGE -1 -1 2 9\n")
    assert "vvp_-1_-1.log" in grader.merge_fault_shards(grade, shards)["detail"]
    plan = json.loads((grade / "fault_shards.json").read_text())
    legacy = {key: value for key, value in plan.items() if key not in ("digests", "controls", "simulator")}
    (grade / "fault_shards.json").write_text(json.dumps(legacy))
    assert "no content digest" in grader.merge_fault_shards(grade, shards)["detail"]


def test_worker_refuses_a_bundle_or_simulator_that_differs(tmp_path, monkeypatch):
    grade = _fake_plan(tmp_path / "prep")
    monkeypatch.setattr(grader, "_simulator_build", lambda vvp: "Icarus other")
    with pytest.raises(ValueError, match="Simulator build 'Icarus other' differs"):
        grader.run_fault_shard(grade, 0, 1, tmp_path / "out.json")
    (grade / "events.waits").write_text("changed")
    with pytest.raises(ValueError, match="events.waits is missing or differs"):
        grader.run_fault_shard(grade, 0, 1, tmp_path / "out.json")
    # A worker has no control logs: they are not part of what it must hold.
    (grade / "events.waits").write_text("events.waits")
    (grade / "vvp_-1_-1.log").unlink()
    monkeypatch.setattr(grader, "_simulator_build", lambda vvp: "Icarus test")
    with pytest.raises(ValueError, match="span boundaries"):
        grader.run_fault_shard(grade, 0, 2, tmp_path / "out.json")


def test_seal_names_a_changed_preparation_or_state_input(tmp_path):
    root = tmp_path / "prep"
    _fake_plan(root)
    for name in sdd_shards.PREPARED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    netlist, sdf = tmp_path / "chip.nl.v", tmp_path / "chip.sdf"
    netlist.write_text("module chip; endmodule\n")
    sdf.write_text("(DELAYFILE)\n")
    shards = SddShards(root)
    with pytest.raises(ValueError, match="preparation did not finish"):
        shards.check(netlist, sdf)
    shards.seal(netlist, sdf)
    shards.check(netlist, sdf)
    expanded = root / sdd_shards.PREPARED[2]
    expanded.write_text("other patterns")
    with pytest.raises(ValueError, match="native_stil_expanded.json is missing or differs"):
        shards.check(netlist, sdf)
    expanded.write_text(sdd_shards.PREPARED[2])
    netlist.write_text("module chip (a); endmodule\n")
    with pytest.raises(ValueError, match="State's netlist differs"):
        shards.check(netlist, sdf)


def test_seal_binds_the_small_delay_size_and_the_liberty_files(tmp_path):
    """A margin declared, or a Liberty file changed, between preparation and merge refuses the merge:
    the shards were graded at the sealed size and classified with the sealed cells."""
    root = tmp_path / "prep"
    grade = _fake_plan(root)
    plan = json.loads((grade / "fault_shards.json").read_text())
    plan["report"]["small_delay_ps"] = 4000
    (grade / "fault_shards.json").write_text(json.dumps(plan))
    for name in sdd_shards.PREPARED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    netlist, sdf, lib = tmp_path / "chip.nl.v", tmp_path / "chip.sdf", tmp_path / "cells.lib"
    netlist.write_text("module chip; endmodule\n")
    sdf.write_text("(DELAYFILE)\n")
    lib.write_text("library (cells) { }\n")
    shards = SddShards(root)
    shards.seal(netlist, sdf, 4000, [lib])
    shards.check(netlist, sdf, 4000, [lib])
    with pytest.raises(ValueError, match="small-delay size 2000 ps differs from the 4000 ps"):
        shards.check(netlist, sdf, 2000, [lib])
    lib.write_text("library (cells) { cell (x) { } }\n")
    with pytest.raises(ValueError, match="State's libraries differs"):
        shards.check(netlist, sdf, 4000, [lib])
    lib.write_text("library (cells) { }\n")
    # A seal that disagrees with its own plan, an older seal, or a hand-edited one: NOT_MEASURED, never a crash.
    shards.seal(netlist, sdf, 2000, [lib])
    with pytest.raises(ValueError, match="differs from the plan's 4000 ps"):
        shards.check(netlist, sdf, 2000, [lib])
    record = json.loads((root / "bundle.json").read_text())
    del record["inputs"]["small_delay_ps"]
    (root / "bundle.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="does not seal the small_delay_ps"):
        shards.check(netlist, sdf, 4000, [lib])
    del record["inputs"]
    (root / "bundle.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="not a complete seal"):
        shards.check(netlist, sdf, 4000, [lib])


def test_pack_holds_what_a_worker_reads(tmp_path):
    import tarfile

    root = tmp_path / "prep"
    grade = _fake_plan(root)
    archive = tmp_path / "worker.tar.gz"
    SddShards(root).pack(archive)
    with tarfile.open(archive) as stream:
        names = sorted(stream.getnames())
    plan = json.loads((grade / "fault_shards.json").read_text())
    assert names == sorted(str(Path(path).relative_to(tmp_path))
                           for path in [grade / "fault_shards.json", *plan["files"]])


def test_witness_selection_is_not_sharded(tmp_path):
    (tmp_path / "input").mkdir()
    (tmp_path / "input/sdd_observations.json").write_text(json.dumps({"loc_witnesses": "w.json"}))
    (tmp_path / "w.json").write_text(json.dumps({"pool": [1]}))
    graded, steps, detail = flow_atpg._sharded_small_delay(
        tmp_path, SddShards(tmp_path / "prep", 2), tmp_path / "x.json", tmp_path / "w",
        {"parallel_scan": {"controls": {}}}, inputs=())
    assert graded == {} and steps[0]["status"] == "NOT_MEASURED" and "witness" in detail


@pytest.mark.parametrize("model", ["transition", "stuck_at"])
def test_sharded_grade_equals_the_single_host_grade(tmp_path, monkeypatch, model):
    """Prepare, grade every span in a separate invocation, merge: the same report, metrics and
    native records as one process grading every fault."""
    import flow_native_adapters
    from test_production_test_fault_grade import CONE_LOGIC, PAR_CONTROLS, PAR_MODELS, PAR_NETLIST, _par_program

    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is in the EDA image, not on this host")
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **_: 2)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *_: ())
    monkeypatch.setattr(grader, "liberty_logic", lambda *_: CONE_LOGIC)
    netlist, models, sdf = (tmp_path / name for name in ("chip.v", "cells.v", "chip.sdf"))
    netlist.write_text(PAR_NETLIST)
    models.write_text(PAR_MODELS)
    sdf.write_text("(DELAYFILE)\n")
    config = {"DESIGN_NAME": "chip", "CELL_VERILOG_MODELS": [str(models)]}
    options = {"state": {"nl": netlist}, "config": config, "chain": ["s0", "s1"], "model": model,
               "parallel_scan": {"controls": PAR_CONTROLS, "shift_value": 1}}
    root = tmp_path / "prepared"
    shards = SddShards(root, 3)
    shards.attach(tmp_path / "transition")
    for name in sdd_shards.PREPARED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(_par_program()) if name.endswith("expanded.json") else name)
    expanded = root / sdd_shards.PREPARED[2]

    single = flow_atpg._grade_production_set(expanded, tmp_path / "single", **options)
    prepared = flow_atpg._sharded_small_delay(tmp_path, shards, expanded, shards.grade, options,
                                              inputs=(netlist, sdf))
    assert prepared[0] == {} and prepared[1][0]["status"] == "NOT_MEASURED"
    assert prepared[2].startswith("sdd_shards_prepared: ")
    shards.check(netlist, sdf)
    plan = json.loads((shards.grade / "fault_shards.json").read_text())
    worker = tmp_path / "worker"  # each span graded by its own invocation
    for index, (first, last) in enumerate(plan["spans"]):
        output = worker / f"{index}" / "shard.json"
        output.parent.mkdir(parents=True)
        monkeypatch.setattr(sys, "argv", ["sdd_shards.py", "run", str(root), str(first), str(last), str(output)])
        assert sdd_shards.main() == 0
        (root / "shards").mkdir(exist_ok=True)
        shutil.copy2(output, root / "shards" / f"{index}.json")
    merged = flow_atpg._sharded_small_delay(tmp_path, shards, expanded, shards.grade, options,
                                            inputs=(netlist, sdf))
    assert merged[0] == single[0] and merged[0]
    assert [step["status"] for step in merged[1]] == [step["status"] for step in single[1]] == ["PASS"]
    # The same records and verdict; the detail adds the route: the plan digest and the shard count.
    route = f"Merged from {len(plan['spans'])} shard files of plan {grader.shard_binding(shards.grade)} "
    assert merged[2].startswith(route) and merged[2].endswith(single[2])
    assert all(step["detail"].startswith(route) for step in merged[1])
    assert set(shards.disclosed()) == {root / "bundle.json", shards.grade / "fault_shards.json",
                                       *(root / "shards").glob("*.json")}

    external, local = (json.loads((directory / "production_test_grade.json").read_text())
                       for directory in (shards.grade, tmp_path / "single"))
    assert external["status"] == local["status"] == "PASS"
    for field in ("faults", "detected", "possibly_detected", "classes", "state_dependent", "first_detection_time_ps",
                  "fault_coverage_pct", "fault_free", "structural_classes", "fault_simulation"):
        assert external.get(field) == local.get(field), field
    prefix = plan["bench"]["prefix"]
    records = lambda paths: sorted((match.groups() for path in paths
                                    for match in grader._GRADE_RE.finditer(path.read_text())),
                                   key=lambda row: int(row[0]))
    assert records(worker.rglob(f"{prefix}_[0-9]*.log")) == records(
        (tmp_path / "single").glob(f"{prefix}_[0-9]*.log"))
    # Re-entry on a changed implementation refuses the prepared directory, naming the input.
    netlist.write_text(PAR_NETLIST + "\n// changed\n")
    with pytest.raises(ValueError, match="State's netlist differs"):
        shards.check(netlist, sdf)
