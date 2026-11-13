"""Clean structural cases must not acquire a blanket source-order finding."""
from pathlib import Path
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rtl_hygiene_lint as L


def _hits(src):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "design.sv"
        path.write_text(src)
        return [f for f in L.lint_file(path) if f.rule == "use-before-declaration"]


def test_pass_clean_decl_before_use():
    src = """module clean(input clk, input rst_n, input [3:0] req,
                          output reg [1:0] gnt);
  wire       any_pending = |req;
  wire [1:0] best_idx = req[0] ? 2'd0 : req[1] ? 2'd1 : 2'd3;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) gnt <= 2'd0;
    else        gnt <= any_pending ? best_idx : gnt;
endmodule
"""
    assert _hits(src) == []

def test_excludes_port_read_in_always():
    # `en`/`q` are PORTS declared (non-ANSI) BELOW the always; ports are never
    # use-before-declaration candidates.
    src = """module p(clk, en, q);
  input clk;
  always @(posedge clk) q <= en;
  input  en;
  output reg q;
endmodule
"""
    assert _hits(src) == []

def test_excludes_localparam_used_before_decl():
    src = """module lp(input clk, input rst_n, input [3:0] d, output reg [3:0] o);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) o <= 4'd0;
    else        o <= d ^ MASK;
  localparam MASK = 4'hA;
endmodule
"""
    assert _hits(src) == []

def test_excludes_generate_assigned_net():
    # `shifted` is declared below the always read but is DRIVEN inside a generate
    # block → excluded.
    src = """module gen(input clk, input rst_n, input [3:0] din, output reg [3:0] o);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) o <= 4'd0;
    else        o <= shifted;
  wire [3:0] shifted;
  genvar gi;
  generate
    for (gi = 0; gi < 4; gi = gi + 1) begin : g
      assign shifted[gi] = din[3-gi];
    end
  endgenerate
endmodule
"""
    assert _hits(src) == []

def test_excludes_hierarchical_and_instance_connection():
    # `sub.flag` (hierarchical) and the `.din(later_net)` instance connection
    # must not be read as a forward reference of a module-scope net.
    src = """module top(input clk, input [3:0] in);
  child u_child(.clk(clk), .din(later_net), .flag(probe));
  wire       probe;
  wire [3:0] later_net = in;
  reg        seen;
  always @(posedge clk) seen <= u_child.flag;
endmodule
"""
    assert _hits(src) == []

def test_excludes_cross_module_reference():
    # The check is STRICTLY module-scoped: a reference in module A to an
    # identifier that is declared ONLY (and later) in a sibling module B is NOT
    # a forward reference of A — A's decl table is built from A's body alone, so
    # B's later `wire shared` never charges against A's use. Zero hits.
    src = """module a(input clk, input d, output reg q);
  always @(posedge clk) q <= shared;
endmodule

module b(input clk, input e, output reg r);
  always @(posedge clk) r <= e;
  wire shared = e;
endmodule
"""
    assert _hits(src) == []

def test_excludes_word_inside_string_literal():
    src = """module s(input clk, output reg done);
  always @(posedge clk) begin
    $display("waiting for ready signal");
    done <= 1'b1;
  end
  wire ready = 1'b0;
endmodule
"""
    # `ready` appears only inside the $display string -> not a read.
    assert _hits(src) == []

def test_excludes_assignment_pattern_member_key():
    # `data_intg:` is the STRUCT FIELD LABEL of the assignment pattern (a name of
    # the LHS type), not a read of the same-named local net declared below.
    src = """module m(input [6:0] src_intg, output logic [6:0] o);
  assign packed_u = '{rsvd: 1'b0, data_intg: src_intg};
  logic [6:0] data_intg;
  assign o = data_intg;
endmodule
"""
    assert _hits(src) == []
