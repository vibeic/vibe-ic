"""Steps 75/96: every timed instance of the netlist the SDF was written for must have its own SDF CELL record.
An instance without one keeps its model's declared delays and limits (often 0), so its flops and gates would
simulate untimed and the corner could read "annotated, no violation". The corner is refused by name instead."""
import pytest

import sdf_gate_sim as native

MODELS = {"cells.v": """
module cell__dff (input CLK, input D, output Q);
  reg q; assign Q = q; always @(posedge CLK) q <= D;
  specify
    (posedge CLK => (Q +: D)) = (0:0:0, 0:0:0);
    $setuphold(posedge CLK, D, 0:0:0, 0:0:0);
  endspecify
endmodule
module cell__dff_1 (input CLK, input D, output Q);
  cell__dff base (.CLK(CLK), .D(D), .Q(Q));
endmodule
module cell__fill_1 ();
endmodule
module cell__tap_1 (input VPWR);
endmodule
module cell__nand2_1 (input A, input B, output Y);
  assign Y = ~(A & B);
  specify
    (A, B *> Y) = (0, 0);
  endspecify
endmodule
module cell__const_1 (output HI);
  assign HI = 1'b1;
  specify
    specparam tpd = 0;
  endspecify
endmodule
"""}

NETLIST = r"""
module chip (input clk, input d, output q);
  wire n1;
  cell__dff_1 _101_ (.CLK(clk), .D(d), .Q(n1));
  cell__dff_1 \u_core.r[3]  (.CLK(clk), .D(n1), .Q(q));
  cell__fill_1 FILLER_0 ();
  cell__tap_1 TAP_0 (.VPWR(1'b1));
endmodule
"""


def cell(name, celltype="cell__dff_1"):
    return (f'(CELL (CELLTYPE "{celltype}") (INSTANCE {name})\n'
            " (DELAY (ABSOLUTE (IOPATH CLK Q (0.1:0.1:0.1) (0.1:0.1:0.1))))\n"
            " (TIMINGCHECK (SETUPHOLD (posedge D) (posedge CLK) (0.3:0.3:0.3) (-0.1:-0.1:-0.1))))\n")


def coverage(text, top="chip"):
    return native.sdf_cell_coverage(text, native.timed_top_instances(NETLIST, top, MODELS))


def sdf(*cells):
    return '(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DIVIDER /)\n(CELL (CELLTYPE "chip") (INSTANCE ))\n' \
        + "".join(cells) + ")\n"


def test_wrapper_of_a_timed_base_cell_is_timed_and_physical_cells_are_not():
    assert native.timed_cell_types(MODELS) == {"cell__dff", "cell__dff_1", "cell__nand2_1"}


def test_a_full_connection_path_is_timed_and_a_specparam_alone_is_not():
    timed = native.timed_cell_types(MODELS)
    assert "cell__nand2_1" in timed and "cell__const_1" not in timed


def test_every_timed_instance_named_is_covered():
    got = coverage(sdf(cell("_101_"), cell(r"u_core\.r\[3\]")))
    assert got == {"timed_instances": 2, "covered": 2, "missing": 0, "missing_instances": []}


def test_a_missing_cell_record_is_named():
    got = coverage(sdf(cell(r"u_core\.r\[3\]")))
    assert got["missing"] == 1 and got["missing_instances"] == ["_101_ (cell__dff_1)"]


def test_an_empty_sdf_covers_nothing():
    got = coverage("")
    assert got["missing"] == 2 and got["covered"] == 0


def test_a_wildcard_instance_covers_its_cell_type():
    got = coverage(sdf(cell("*")))
    assert got["missing"] == 0


def test_a_record_for_another_cell_type_or_name_does_not_cover():
    got = coverage(sdf(cell("_999_"), cell("*", "cell__other_1")))
    assert got["missing"] == 2


def test_only_timed_top_level_instances_are_listed():
    assert native.timed_top_instances(NETLIST, "chip", MODELS) == {"_101_": "cell__dff_1", "u_core.r[3]": "cell__dff_1"}


def test_netlist_without_the_top_module_is_refused():
    with pytest.raises(ValueError, match="no module 'other'"):
        coverage(sdf(cell("_101_")), top="other")


def test_the_gate_names_missing_records_as_a_refusal():
    import inspect
    import flow_native_verification as fnv
    source = inspect.getsource(fnv.gls)
    assert "SDF_CELL_RECORDS_MISSING" in source and "sdf_cell_coverage" in source
