"""A generate wire is judged by the drivers of its scoped native nets, never by a like-named net alone."""
import json
import shutil
import subprocess
import sys

import pytest

import rtl_hygiene_lint as lint

pytestmark = pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")

CHILDREN = """module child(input wire a, output wire y);
assign y = a;
endmodule
module reader(inout wire io, output wire z);
assign z = io;
endmodule
"""
DRIVEN = """module outer(input wire clk, input wire [3:0] x, output wire [3:0] y, output wire z);
genvar j;
generate
  if (1) begin : driven
    wire [3:0] lanes;
    for (j = 0; j < 4; j = j + 1) begin : bits
      child u(.a(x[j]), .y(lanes[j]));
    end
    assign y = lanes;
  end
"""
QUIET = "  assign z = x[0];\n"


def _source(other=QUIET):
    return CHILDREN + DRIVEN + other + "endgenerate\nendmodule\n"


def _lint(tmp_path, suffix, source):
    rtl = tmp_path / ("outer" + suffix)
    rtl.write_text(source)
    report = tmp_path / "findings.json"
    done = subprocess.run([sys.executable, lint.__file__, str(rtl), "--top", "outer", "--severity", "ERROR",
                           "--json", str(report)], capture_output=True, text=True, check=False)
    return done, json.loads(report.read_text()) if report.is_file() else []


@pytest.fixture(params=[".v", ".sv"])
def suffix(request):
    if request.param == ".sv":
        probe = subprocess.run(["yosys", "-Q", "-T", "-p", "help read_slang"], capture_output=True, text=True)
        if "No such command" in probe.stdout + probe.stderr:
            pytest.skip("the SystemVerilog frontend is not installed")
    return request.param


def test_a_generate_wire_driven_bit_by_bit_by_instances_passes(tmp_path, suffix):
    done, findings = _lint(tmp_path, suffix, _source())
    assert done.returncode == 0, done.stdout + done.stderr
    assert findings == []


@pytest.mark.parametrize("source", [
    _source().replace("j < 4", "j < 3"),
    _source("""  if (1) begin : other
    wire [3:0] lanes;
    assign z = ^lanes;
  end
"""),
    _source("""  if (1) begin : other
    reg [3:0] lanes [0:1];
    assign z = ^lanes[x[0]];
  end
"""),
    _source("""  if (1) begin : other
    (* nomem2reg *) reg [3:0] lanes [0:1];
    assign z = ^lanes[x[0]];
  end
"""),
    _source("""  if (1) begin : other
    wire [3:0] lanes, seen;
    for (j = 0; j < 4; j = j + 1) begin : bits
      reader r(.io(lanes[j]), .z(seen[j]));
    end
    assign z = ^seen;
  end
"""),
], ids=["one-bit-undriven", "other-scope-wire", "other-scope-array", "other-scope-nomem2reg-array",
        "other-scope-inout-only"])
def test_an_undriven_net_of_that_name_still_fails(tmp_path, suffix, source):
    done, findings = _lint(tmp_path, suffix, source)
    assert done.returncode == 1, done.stdout + done.stderr
    assert (any(f["rule"] == "undriven-wire" and f["symbol"] == "lanes" for f in findings)
            or any(f["rule"] == "native-elaboration-unresolved" for f in findings)), findings
