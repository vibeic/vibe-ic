"""Independent Step 67 controls through the shipped adapter and native Yosys."""
import json
from pathlib import Path
import shutil

import pytest

from flow_native_adapters import execute

DOCS = """# Production scan test

The chip must implement full scan of all functional flip-flops.
Provide one serial scan chain.
Scan enable pin is `mode`.
Scan input pin is `serial`.
Scan output pin is `scan_result`.
Scan clock is `clk`.
With `mode` at 0, the chip must retain all functional behaviour.
"""


def scan_cell(name, high_capture=False):
    polarity = "SE" if high_capture else "!SE"
    shift = "!SE" if high_capture else "SE"
    role = "test_scan_enable_inverted" if high_capture else "test_scan_enable"
    return f"""
    cell({name}) {{
      ff(IQ, IQN) {{ clocked_on: "CLK"; next_state: "(D & {polarity}) | (SI & {shift})"; }}
      pin(CLK) {{ direction: input; clock: true; }}
      pin(D) {{ direction: input; }}
      pin(SI) {{ direction: input; }}
      pin(SE) {{ direction: input; }}
      pin(Q) {{ direction: output; function: "IQ"; }}
      test_cell() {{
        ff(IQ, IQN) {{ clocked_on: "CLK"; next_state: "D"; }}
        pin(SI) {{ direction: input; signal_type: test_scan_in; }}
        pin(SE) {{ direction: input; signal_type: {role}; }}
      }}
    }}
    """


@pytest.mark.parametrize("case", [
    "direct_wrong_polarity", "buffer_wrong_polarity", "inverter_wrong_polarity",
    "gated_wrong_polarity", "second_enable", "functional_reader", "functional_logic",
    "one_stage", "mode_also_data",
])
def test_async_finding_survives_scan_tie(tmp_path, case):
    if not shutil.which("yosys"):
        pytest.fail("This review requires native Yosys")
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(DOCS)
    generated = tmp_path / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "unit",
        "top_ports": [
            {"name": "clk", "direction": "input"},
            {"name": "raw_async", "direction": "input", "timing_class": "asynchronous",
             "timing_class_sources": [{"file": "input/docs/requirements.md", "line": 1}]},
        ],
    }))
    liberty = tmp_path / "scan.lib"
    liberty.write_text(
        "library(example) {" + scan_cell("capture_low") + scan_cell("capture_high", True)
        + """
        cell(and2) {
          pin(A) { direction: input; } pin(B) { direction: input; }
          pin(Y) { direction: output; function: "A & B"; }
        }
        cell(buf1) {
          pin(A) { direction: input; }
          pin(Y) { direction: output; function: "A"; }
        }
        cell(inv1) {
          pin(A) { direction: input; }
          pin(Y) { direction: output; function: "!A"; }
        }
        }
        """
    )
    cell = "capture_high" if case in {
        "direct_wrong_polarity", "buffer_wrong_polarity", "gated_wrong_polarity", "second_enable",
    } else "capture_low"
    enable = "mode"
    first_d = "raw_async"
    combinational = ""
    if case == "gated_wrong_polarity":
        enable = "local_mode"
        combinational = "and2 gate (.A(mode), .B(permit), .Y(local_mode));"
    elif case in {"buffer_wrong_polarity", "inverter_wrong_polarity"}:
        enable = "local_mode"
        gate = "buf1" if case == "buffer_wrong_polarity" else "inv1"
        combinational = f"{gate} gate (.A(mode), .Y(local_mode));"
    elif case == "second_enable":
        enable = "independent_mode"
    elif case in {"functional_logic", "mode_also_data"}:
        first_d = "local_data"
        other = "mode" if case == "mode_also_data" else "permit"
        combinational = f"and2 data_gate (.A(raw_async), .B({other}), .Y(local_data));"
    second = ("assign q = first_q;" if case == "one_stage" else
              "capture_low second (.CLK(clk), .SE(mode), .D(first_q), .SI(first_q), .Q(q));")
    debug = "first_q" if case == "functional_reader" else "1'b0"
    netlist = tmp_path / "mapped.v"
    netlist.write_text(f"""
    module unit(input clk, mode, serial, raw_async, permit, independent_mode,
                output q, scan_result, debug_out);
      wire first_q, local_mode, local_data;
      {combinational}
      {cell} first (.CLK(clk), .SE({enable}), .D({first_d}), .SI(serial), .Q(first_q));
      {second}
      capture_low successor (.CLK(clk), .SE(mode), .D(serial), .SI(first_q), .Q(scan_result));
      assign debug_out = {debug};
    endmodule
    """)
    result = execute(tmp_path, tmp_path / "native", {"adapter": "implemented_cdc"}, {},
                     state={"nl": str(netlist)}, config={"DESIGN_NAME": "unit", "LIB": [str(liberty)]})
    report = next(Path(p) for p in result["reports"] if p.endswith("cdc.json"))
    evidence = json.loads(report.read_text())
    findings = [(f["rule"], f.get("subject"), f.get("message")) for f in evidence["findings"]]
    metric = result["metrics"].get("new_unexplained_crossings")
    records = evidence["async_input_synchronisers"]["synchronisers"]
    snippet = (report.parent / "normalize.ys").read_text()
    print(f"{case}: metric={metric} records={len(records)} findings={findings} script={snippet}")
    assert metric is not None and metric > 0
    assert any(rule == "ASYNC_INPUT_NO_SYNC" for rule, _, _ in findings)
