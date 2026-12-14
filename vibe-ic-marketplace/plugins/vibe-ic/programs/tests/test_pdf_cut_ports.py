"""Path-delay SAT on colliding and distinct OpenSTA output spellings (#4131)."""
import shutil

import pytest

import path_delay_fault_atpg_run as pdf


CASES = ("bus", "reverse", "dotted", "inout", "signed", "reg", "wire",
         "parameter", "attribute", "multi", "ansi", "quote", "comments",
         "padded", "outside", "escaped", "plain", "ascending")


def _cut(case, swap):
    scalar = {"dotted": r"\a.b[1] ", "padded": r"\data[03] ", "outside": r"\data[9] ",
              "plain": "plain"}.get(case, r"\data[3] ")
    bus, span, bit = "data", "[3:2]", "[3]"
    if case == "dotted":
        bus, span, bit = "\\a.b ", "[2:0]", "[1]"
    if case in ("escaped", "plain"):
        bus, span, bit = "observe", "", ""
    if case == "ascending":
        span = "[2:3]"
    kind = {"bus": "output", "reverse": "output", "dotted": "output", "inout": "inout",
            "reg": "output reg signed", "wire": "output wire signed",
            "attribute": "(* keep *) output signed"}.get(case, "output signed" if span else "output")
    prefix = ""
    if case == "parameter":
        prefix, span = "parameter HI=3;", "[HI:2]"
    ports = [(scalar, "output " + scalar), (bus, f"{kind} {span} {bus}")]
    if case == "reverse":
        ports.reverse()
    if case == "multi":
        ports[1] = (bus + ", spare", ports[1][1] + ", spare")
    if case == "quote":
        ports.insert(1, ('\\w" ', 'output \\w" '))
    if case == "comments":
        ports.insert(1, ("\\w/* ", "output \\w/* "))
        ports.append(("\\w*/ ", "output \\w*/ "))
    pins = [
        ("q", "input q"), ("din", "input din"), ("\\q.d ", "output \\q.d ")]
    pins += ports
    header = ", ".join(d if case == "ansi" else n for n, d in pins)
    decl = "" if case == "ansi" else "\n".join(d + ";" for _, d in pins)
    toggle, held = (bus + bit, scalar) if swap else (scalar, bus + bit)
    logic = f"assign \\q.d = din;\nassign {toggle} = q;\nassign {held} = q ^ q;"
    return f"module core({header});\n{prefix}\n{decl}\n{logic}\nendmodule\n"


@pytest.mark.skipif(not shutil.which("yosys") or not pdf._tdf._CE.no_container_route(),
                    reason="run inside the native Yosys image")
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("swap", [False, True])
def test_cut_output_grades(tmp_path, monkeypatch, case, swap):
    # Supply both OpenSTA endpoint records even when the names coincide.
    # Yosys elaborates the actual declaration and solves both LOC variants.
    controls = {"padded": ("data[03]", "data[3]"), "outside": ("data[9]", "data[3]"),
                "escaped": ("data[3]", "observe"), "plain": ("plain", "observe")}
    shared = "a.b[1]" if case == "dotted" else "data[3]"
    names = controls.get(case, (shared, shared))
    paths = [dict(startpoint="q", start_kind="ff", start_edge="^", endpoint=name,
                  end_kind="output", end_edge="^", arrival=8, slack=12, required=20, hops=[])
             for name in names]
    (tmp_path / "flat.v").write_text(_cut(case, swap))
    monkeypatch.setattr(pdf._tdf, "_selected_sequential_cells", lambda *a, **k: (None, "unit"))
    monkeypatch.setattr(pdf._tdf, "_ensure_cut", lambda *a, **k: (True, "unit"))
    monkeypatch.setattr(pdf, "_timing_inputs_present", lambda *a: (True, []))
    monkeypatch.setattr(pdf, "_run_opensta_paths", lambda *a, **k: (True, "", "unit"))
    monkeypatch.setattr(pdf, "parse_sta_paths", lambda *a: paths)
    monkeypatch.setattr(pdf, "_parse_period_ns", lambda *a: 20)
    rc, result = pdf.run_pdf_atpg(tmp_path, "flat.v", "cut.v", "flat.v", "net.v",
                                  "clk.sdc", "net.spef", "cells.lib", "core", "clk",
                                  None, 0, None, .3, None)
    records = result.get("path_records", [])
    assert len(records) == 2, result.get("reasons")
    if case not in controls:
        assert rc == 2 and result["verdict"] == "NOT_MEASURED"
        assert all(r["status"] == "NOT_MEASURED" and not r.get("covered") for r in records)
        assert "pdf_sensitised_coverage_pct" not in result
    else:
        assert rc == 0
        for key in ("nr_verdict", "robust_verdict"):
            assert {r["endpoint"]: r[key] for r in records} == {names[swap]: "DET", names[not swap]: "RED"}
