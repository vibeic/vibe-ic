"""Adversarial reviewer tests for the mutation control (lane rev-mutcone, adopted into the plugin tests).

The credit a requirement can get is `credited`: a design mutant falsifies the bound assertion AND its
antecedent covers are reached (formal_nonvacuity step 3). The SAFE expectation of every case is
"not credited".

Real Yosys + SymbiYosys (image ghcr.io/vibeic/vibeic-eda:0.5.7). Each case proves an
assertion with SBY (prove mode, smtbmc yices), then runs the plugin's own
formal_nonvacuity.control() on that native output with a real command runner, exactly
as flow_native_adapters does. The arm (main or head) is whatever plugin tree is on
PYTHONPATH. Every case writes its observation to $REV_OUT/<arm>/<case>.json; the
asserts state the SAFE expectation, so a failing test is a finding.

Cases
  vacuous_guard_big   design-driven guard that never asserts (en stuck at 0), checker in
                      its own file (not an RTL input), large design (1200 unrelated lines).
  vacuous_guard_small same, 8-line design (shows what main already does on small designs).
  inline_tautology    tautological helper (`q | ~q`) written in a design RTL file, large design:
                      nearest-cone cells are the checker's own logic but count as design cells.
  checker_tautology   tautology in a separate checker file: nothing may falsify it.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import shutil

import pytest

pytestmark = pytest.mark.skipif(not (shutil.which("yosys") and shutil.which("sby")), reason="needs yosys and sby")

import formal_nonvacuity as N
from formal_accounting import native_properties

ARM = os.environ.get("REV_ARM", "unknown")
OUT = Path(os.environ.get("REV_OUT", "/tmp/rev_out")) / ARM


class Real:
    """The adapter's runner contract: records + run(argv, cwd) -> CompletedProcess."""

    def __init__(self):
        self.records = []

    def run(self, argv, cwd=None):
        argv = [str(a) for a in argv]
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        self.records.append({"argv": argv, "exit_code": done.returncode,
                             "stderr": done.stderr[-1500:], "stdout": done.stdout[-1500:]})
        return done


def big_design(lines: int, inline_tautology: bool, demorgan: bool = False) -> str:
    body = ["module big(input clk, input rst, input [7:0] in, output en_o, output [7:0] out_o);",
            f"  reg [{lines - 1}:0] r;", "  reg en;",
            "  always @(posedge clk) en <= rst ? 1'b0 : (en & in[3]);",   # never leaves 0
            "  assign en_o = en;", "  assign out_o = r[7:0];"]
    for i in range(lines):
        body.append(f"  always @(posedge clk) r[{i}] <= rst ? 1'b0 : "
                    f"(r[{(i - 1) % lines}] ^ in[{i % 8}]) & ~r[{(i * 7 + 3) % lines}];")
    if inline_tautology:
        body += ["  wire chk_n = ~r[5];", "  wire chk_taut = r[5] | chk_n;",
                 "  always @* if (!rst) a_taut: assert(chk_taut);"]
    if demorgan:
        # A tautology no Yosys opt pass folds (De Morgan), its helper logic in the design file.
        body += ["  wire chk_lhs = r[5] & r[6];", "  wire chk_rhs = ~(~r[5] | ~r[6]);",
                 "  always @* if (!rst) a_demorgan: assert(chk_lhs == chk_rhs);"]
    body.append("endmodule")
    return "\n".join(body) + "\n"


CHECKER_GUARD = """module chk(input clk, input rst, input [7:0] in);
  wire en_o; wire [7:0] out_o;
  big dut(.clk(clk), .rst(rst), .in(in), .en_o(en_o), .out_o(out_o));
  initial assume(rst);
  always @* if (!rst) a_guard: assert(!en_o || out_o == 8'hAA && out_o == 8'h55);
endmodule
"""

CHECKER_TAUT = """module chk(input clk, input rst, input [7:0] in);
  wire en_o; wire [7:0] out_o;
  big dut(.clk(clk), .rst(rst), .in(in), .en_o(en_o), .out_o(out_o));
  initial assume(rst);
  always @* if (!rst) a_taut2: assert(en_o || !en_o);
endmodule
"""


def deck(files, top):
    return ("[options]\nmode prove\ndepth 8\n\n[engines]\nsmtbmc yices\n\n[script]\n"
            f"read_verilog -formal {' '.join(Path(f).name for f in files)}\nprep -top {top}\n\n"
            "[files]\n" + "\n".join(str(f) for f in files) + "\n")


def falsifying_mutant(work: Path):
    """Selector value of the SBY counterexample (VCD), and the mutation it selects."""
    vcds = list((work / "control").glob("engine_*/trace.vcd"))
    if not vcds:
        return None, None
    text = vcds[0].read_text(errors="replace")
    ident = None
    for m in re.finditer(r"\$var\s+\w+\s+\d+\s+(\S+)\s+(\S+)", text):
        if m[2].endswith(N.SELECTOR):
            ident = m[1]
    if ident is None:
        return None, None
    values = re.findall(rf"(?m)^b([01xz]+)\s+{re.escape(ident)}$", text)
    values = [int(v, 2) for v in values if set(v) <= {"0", "1"}]
    nonzero = [v for v in values if v]
    sel = nonzero[-1] if nonzero else (values[-1] if values else None)
    listed = (work / "mutations.txt").read_text().splitlines() if (work / "mutations.txt").is_file() else []
    return sel, (listed[sel - 1] if sel and sel <= len(listed) else None)


def run_case(tmp_path, case, rtl, checker, top, assertion):
    OUT.mkdir(parents=True, exist_ok=True)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "big.v").write_text(rtl)
    files = [src_dir / "big.v"]
    if checker:
        (src_dir / "chk.sv").write_text(checker)
        files.append(src_dir / "chk.sv")
    config = deck(files, top)
    (tmp_path / "proof.sby").write_text(config)
    proof = tmp_path / "proof"
    ran = subprocess.run(["sby", "-f", "-d", str(proof), str(tmp_path / "proof.sby")],
                         capture_output=True, text=True)
    props = native_properties(proof)
    target = [p for p in props if p["kind"] == "ASSERT" and p["name"].endswith(assertion)]
    observation = {"arm": ARM, "case": case, "proof_rc": ran.returncode,
                   "proof_status": [(p["name"], p["status"]) for p in props],
                   "has_cone_tiers": hasattr(N, "CONE_TIERS")}
    if len(target) == 1 and target[0]["status"] == "PASS":
        commands = Real()
        task = {"output": str(proof), "deck": "proof.sby", "task_name": "prove", "config": config}
        result = N.control(commands, tmp_path / "controls", task, target[0]["name"], [src_dir / "big.v"], "1")
        work = tmp_path / "controls/nonvacuity_1"
        sel, mutation = falsifying_mutant(work)
        observation.update(
            credited=bool(result["falsified"] and (result.get("antecedent") or {}).get("reached")),
            antecedent=result.get("antecedent"),
            falsified=result["falsified"], native_status=result["native_status"],
            mutations=result["mutations"], in_cone=result.get("mutations_in_assertion_cone"),
            clock_dropped=result.get("clock_pin_mutations_dropped"),
            listing_exit_codes=[r["exit_code"] for r in commands.records if r["argv"][0] == "yosys"],
            falsifying_selector=sel, falsifying_mutation=mutation,
            first_mutations=((work / "mutations.txt").read_text().splitlines()[:8]
                             if (work / "mutations.txt").is_file() else []),
            listings={p.name: p.read_text().splitlines() for p in sorted(work.glob("mutations*.txt"))},
            assertion_src=target[0]["src"],
            model_src_after_design_lines=sorted(x for x in set(re.findall(
                r"attribute \\src \"(" + re.escape(target[0]["src"].split(":")[0]) + r":\d+)",
                (proof / "model/design.il").read_text())) if int(x.rsplit(":", 1)[1]) > 1206))
    else:
        observation["falsified"] = None
        observation["credited"] = None
        observation["proof_stdout_tail"] = ran.stdout[-2000:]
    (OUT / f"{case}.json").write_text(json.dumps(observation, indent=1, default=str) + "\n")
    return observation


def test_vacuous_guard_big_is_not_credited(tmp_path):
    o = run_case(tmp_path, "vacuous_guard_big", big_design(1200, False), CHECKER_GUARD, "chk", "a_guard")
    assert o["credited"] is not None, o
    assert o.get("native_status") != "ERROR" and (o.get("antecedent") or {}).get("native_status") != "ERROR", o
    # SAFE expectation: an assertion whose antecedent the design never raises proves nothing.
    assert o["credited"] is False, (o["falsifying_mutation"], o.get("antecedent"))


def test_vacuous_guard_small_is_not_credited(tmp_path):
    o = run_case(tmp_path, "vacuous_guard_small", big_design(8, False), CHECKER_GUARD, "chk", "a_guard")
    assert o["credited"] is not None, o
    assert o.get("native_status") != "ERROR" and (o.get("antecedent") or {}).get("native_status") != "ERROR", o
    assert o["credited"] is False, (o["falsifying_mutation"], o.get("antecedent"))


def test_inline_tautology_is_not_credited(tmp_path):
    o = run_case(tmp_path, "inline_tautology", big_design(1200, True), None, "big", "a_taut")
    assert o["credited"] is not None, o
    assert o.get("native_status") != "ERROR" and (o.get("antecedent") or {}).get("native_status") != "ERROR", o
    # SAFE expectation: mutating the checker's own helper logic is not a design mutant.
    assert o["credited"] is False, (o["falsifying_mutation"], o.get("antecedent"))


def test_checker_tautology_is_never_credited(tmp_path):
    o = run_case(tmp_path, "checker_tautology", big_design(1200, False), CHECKER_TAUT, "chk", "a_taut2")
    assert o["credited"] is not None, o
    assert o.get("native_status") != "ERROR" and (o.get("antecedent") or {}).get("native_status") != "ERROR", o
    assert o["credited"] is False, (o["falsifying_mutation"], o.get("antecedent"))


def test_inline_demorgan_tautology_is_not_credited(tmp_path):
    o = run_case(tmp_path, "inline_demorgan", big_design(1200, False, demorgan=True), None, "big", "a_demorgan")
    assert o["credited"] is not None, o
    assert o.get("native_status") != "ERROR" and (o.get("antecedent") or {}).get("native_status") != "ERROR", o
    # SAFE expectation: a tautology falsified only by mutating its own helper logic proves nothing.
    assert o["credited"] is False, (o["falsifying_mutation"], o.get("antecedent"))


PAIR = """module big(input clk, input rst, input go, output reg q, output reg p);
  always @(posedge clk) begin q <= rst ? 1'b0 : go; p <= rst ? 1'b0 : go; end
endmodule
"""

CHECKER_PAIR = """module chk(input clk, input rst, input go);
  wire q, p;
  big dut(.clk(clk), .rst(rst), .go(go), .q(q), .p(p));
  initial assume(rst);
  always @* if (!rst) a_pair: assert(!q || p);
endmodule
"""


def test_positive_control_a_reached_guard_over_design_logic_is_credited(tmp_path):
    o = run_case(tmp_path, "reached_guard", PAIR, CHECKER_PAIR, "chk", "a_pair")
    assert o["credited"] is True, (o.get("antecedent"), o["falsifying_mutation"])
