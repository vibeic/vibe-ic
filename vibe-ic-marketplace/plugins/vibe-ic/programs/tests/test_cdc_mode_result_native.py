"""Native Step 67 controls: result completeness and whole-row fallback."""
import json
from pathlib import Path
import shutil

import pytest

from flow_native_adapters import execute
from test_cdc_mode_native_review import DOCS, scan_cell


@pytest.mark.parametrize("case", [
    "full_bus", "short_bus", "wrong_flop", "missing_l9", "damaged_l9", "empty_l9",
    "stale_l9", "duplicate_l9", "nan_l9", "wrong_pin", "missing_mode", "fallback",
    "no_declared_async",
])
def test_selected_result_preserves_functional_capture_or_untied_row(tmp_path, case):
    assert shutil.which("yosys"), "native Yosys is required"
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    doc = docs / "requirements.md"
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    intent = DOCS + "Both bits of raw_async must be captured in functional operation.\n"
    port_rows = [
        {"name": "clk", "direction": "input"},
        {"name": "raw_async", "direction": "input", "width": 2,
         "timing_class": "asynchronous",
         "timing_class_sources": [{"file": "input/docs/requirements.md", "line": 10}]},
    ]
    fields = {"top_module": "unit", "top_ports": port_rows}
    if case == "stale_l9":
        fields["top_module"] = "previous_unit"
    elif case == "empty_l9":
        fields["top_ports"] = []
    if case == "no_declared_async":
        port_rows[1].pop("timing_class")
        port_rows[1].pop("timing_class_sources")
    if case == "duplicate_l9":
        port_rows.append(port_rows[-1])
    if case != "missing_l9":
        l9.write_text({
            "damaged_l9": '{"top_ports":[',
            "nan_l9": '{"top_module": "unit", "top_ports": NaN}',
        }.get(case, json.dumps(fields)))
    liberty = tmp_path / "scan.lib"
    liberty.write_text("library(example) {" + scan_cell("scanff") + """
      cell(and2) {
        pin(A) { direction: input; } pin(B) { direction: input; }
        pin(Y) { direction: output; function: "A & B"; }
      }
    }""")
    # All scan cells share the correct low capture polarity and form one chain.
    # The only logic error is the AND on the functional D input of 'second'.
    good_capture = "1'b0" if case == "fallback" else "raw_async[0]"
    extra = (
        "scanff extra (.CLK(clk), .D(raw_async[1]), .SI(q1), .SE(mode), .Q(debug_out));"
        if case == "wrong_flop" else "assign debug_out = q1;"
    )
    if case == "full_bus":
        extra = "scanff extra (.CLK(clk), .D(q1), .SI(q1), .SE(mode), .Q(debug_out));"
    tail = "debug_out" if case in {"full_bus", "wrong_flop"} else "q1"
    late_capture = "raw_async[1]" if case == "full_bus" else "late_data"
    netlist = tmp_path / "mapped.v"
    netlist.write_text(f"""
    module unit(input clk, mode, serial, input [1:0] raw_async, output q, scan_result, debug_out);
      wire first_q, late_data, q1;
      and2 masker (.A(raw_async[1]), .B(mode), .Y(late_data));
      scanff first (.CLK(clk), .D({good_capture}), .SI(serial), .SE(mode), .Q(first_q));
      scanff follower (.CLK(clk), .D(first_q), .SI(first_q), .SE(mode), .Q(q));
      scanff second (.CLK(clk), .D({late_capture}), .SI(q), .SE(mode), .Q(q1));
      {extra}
      assign scan_result = {tail};
    endmodule
    """)

    def run(requirements):
        doc.write_text(requirements)
        row = execute(tmp_path, tmp_path / "native", {"adapter": "implemented_cdc"}, {},
                      state={"nl": str(netlist)}, config={"DESIGN_NAME": "unit", "LIB": [str(liberty)]})
        assert row["ran"] and row["exit_code"] == 0, row
        report = next(Path(p) for p in row["reports"] if p.endswith("/cdc.json"))
        graph = next(Path(p) for p in row["reports"] if p.endswith("/graph.json"))
        return row, report.read_bytes(), json.loads(report.read_bytes()), graph

    untied, main_bytes, baseline, base_graph = run(intent.rsplit("With", 1)[0])
    attempted = intent
    if case == "wrong_pin":
        attempted = intent.replace("`mode`", "`wrong_mode`")
    elif case == "missing_mode":
        attempted = intent.rsplit("With", 1)[0]
    row, current_bytes, current, graph = run(attempted)

    def witnesses(report):
        return [(r["rule"], r["evidence"].get("port"), r["evidence"].get("flop"))
                for r in report["findings"]]
    print(case, "untied", untied["metrics"], witnesses(baseline), "candidate",
          row["metrics"], witnesses(current), "records",
          [(r["port"], r["port_bit_index"], r["stage1_instance"])
           for r in current["async_input_synchronisers"]["synchronisers"]],
          "public command logs", [Path(p).name for p in row["reports"] if p.endswith(".log")])
    if case != "no_declared_async":
        assert untied["metrics"]["new_unexplained_crossings"] > 0
    if case == "full_bus":
        assert row["metrics"]["new_unexplained_crossings"] == 0
        assert [r["port_bit_index"] for r in current["async_input_synchronisers"]["synchronisers"]] == [0, 1]
        assert "Functional-mode analysis used with mode = 0" in row["detail"]
        logs = [Path(p) for p in row["reports"] if p.endswith(".log")]
        assert [p.name for p in logs] == ["command_1.log", "command_2.log", "command_1.log"]
        assert logs[-1].parent.name == "functional_mode"
        # Both analyses' pin-level graphs are listed for the GLS binder.
        pin_graphs = [str(graph.parent.parent / "graph_raw.json"), str(graph.parent / "graph_functional_pins.json")]
        assert [p for p in row["reports"] if p in pin_graphs] == pin_graphs
        assert all(Path(p).is_file() for p in pin_graphs)
    elif case == "no_declared_async":
        assert (current_bytes, graph.read_bytes()) == (main_bytes, base_graph.read_bytes())
        assert not (graph.parent / "functional_mode").exists()
        assert row["metrics"] == untied["metrics"]
        assert row["detail"] == untied["detail"]
        assert [Path(p).relative_to(graph.parent) for p in row["reports"]] == [
            Path(p).relative_to(base_graph.parent) for p in untied["reports"]
        ]
    elif case == "wrong_flop":
        assert row["metrics"]["new_unexplained_crossings"] >= 1
        assert any(port == "raw_async" and flop == "debug_out"
                   for _, port, flop in witnesses(current))
    else:
        assert (current_bytes, row["metrics"]) == (main_bytes, untied["metrics"])
        assert graph.read_bytes() == base_graph.read_bytes()
        assert [(Path(p).parent.name.startswith("native_"), Path(p).name)
                for p in row["reports"]] == [
                    (True, Path(p).name) for p in untied["reports"]]
