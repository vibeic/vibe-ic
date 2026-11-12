"""Fresh explicit mapping and counter contracts; no external design data."""
import copy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bit_mapping_synth as bits
import calendar_counter_synth as calendar


def ref(signal, hi, lo):
    return {"signal": signal, "hi": hi, "lo": lo}


def contract():
    return [{"kind": "width_convert", "in_width": 2, "out_width": 2},
            {"kind": "bit_mapping", "target": ref("result", 1, 0),
             "source": ref("sample", 1, 0), "transform": "identity"}]


@pytest.mark.parametrize("change", ["source", "operand", "range", "control"])
def test_mapping_missing_facts_are_not_replaced_by_another_function(change):
    items = contract()
    if change == "source":
        items[1].pop("source")
    elif change == "operand":
        items[1]["transform"] = "xor"
    elif change == "range":
        items[1]["source"] = ref("sample", 3, 2)
    else:
        items[1]["condition"] = {"signal": "result", "value": 0}
        complement = copy.deepcopy(items[1])
        complement["condition"]["value"] = 1
        items.append(complement)
    made = bits.plan(items)
    assert made["status"] == "REFUSED", made


def test_mapping_multiple_controls_require_a_defined_combination():
    items = contract()[:1]
    for signal in ("choose", "invert"):
        for value in (0, 1):
            row = contract()[1]
            row["condition"] = {"signal": signal, "value": value}
            row["transform"] = "invert" if value else "identity"
            items.append(row)
    assert bits.plan(items)["status"] == "REFUSED"


def test_mapping_indirect_feedback_is_refused():
    items = contract()[:1]
    items += [{"kind": "bit_mapping", "target": ref("result", 1, 1),
               "source": ref("result", 0, 0), "transform": "identity"},
              {"kind": "bit_mapping", "target": ref("result", 0, 0),
               "source": ref("result", 1, 1), "transform": "identity"}]
    assert bits.plan(items)["status"] == "REFUSED"


def calendar_spec(style="Synchronous", edge="falling", reset="reset_guard"):
    return f"""Module name: calendar_unit
Two cascaded modulo counters. alpha counts from 0 to 4. beta counts from 0 to 2.
alpha increments every clock cycle. When alpha=4, beta increments.
{style} active-low reset sets all fields to zero. On the {edge} edge of clk.
- input clk
- input {reset}
- output alpha (3 bits)
- output beta (3 bits)
"""


def run(tmp_path, rtl, tb):
    assert shutil.which("iverilog") and shutil.which("vvp")
    src = tmp_path / "case.sv"
    src.write_text(rtl + tb)
    binary = tmp_path / "simulation"
    c = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(binary), str(src)], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr
    v = subprocess.run(["vvp", str(binary)], capture_output=True, text=True)
    assert v.returncode == 0 and "CHECKED" in v.stdout, v.stdout + v.stderr


@pytest.mark.parametrize("style,edge,reset", [
    ("Synchronous", "falling", "reset_guard"),
    ("Asynchronous", "rising", "reset_n"),
])
def test_calendar_uses_actual_reset_name_style_and_edge(tmp_path, style, edge, reset):
    rtl = calendar.synth(calendar_spec(style, edge, reset))
    assert rtl
    level = 0 if edge == "falling" else 1
    run(tmp_path, rtl, f"""
module tb;reg clk={1-level},rst=0;wire [2:0]alpha,beta;integer n;
calendar_unit u(.clk(clk),.{reset}(rst),.alpha(alpha),.beta(beta));
initial begin #1;clk={level};#1;clk={1-level};rst=1;
for(n=1;n<=45;n=n+1)begin #1;clk={level};#1;
if(alpha!==(n%5) || beta!==((n/5)%3))$fatal(1,"cascade");clk={1-level};end
$display("CHECKED");$finish;end endmodule
""")


@pytest.mark.parametrize("old,new", [
    ("Synchronous ", ""),
    ("active-low ", ""),
    ("sets all fields to zero", "is provided"),
    ("On the falling edge of clk.", ""),
    ("When alpha=4, beta increments.", ""),
    ("alpha increments every clock cycle.", ""),
    ("When alpha=4", "When alpha=1"),
    ("alpha counts from 0 to 4.", "alpha counts from 0 to 4. alpha counts from 0 to 3."),
    ("- output alpha (3 bits)", "- output alpha (2 bits)"),
])
def test_calendar_does_not_invent_control_range_or_cascade(old, new):
    assert calendar.synth(calendar_spec().replace(old, new)) is None


def three_field_spec(operator):
    return ("Module name: calendar_unit\n"
            "delta counts from 0 to 3. epsilon counts from 0 to 5. zeta counts from 0 to 1.\n"
            "delta increments every clock cycle. When delta=3, epsilon increments.\n"
            f"When delta=3 {operator} epsilon=5, zeta increments.\n"
            "Synchronous active-high reset sets all fields to zero. Update on posedge clk.\n"
            "module calendar_unit(input clk, input reset, output [1:0] delta, output [2:0] epsilon, output zeta);\nendmodule\n")


def test_disjunctive_carry_does_not_become_a_conjunction():
    assert calendar.synth(three_field_spec("OR")) is None


def test_conjunctive_three_field_carry_remains_executable(tmp_path):
    rtl = calendar.synth(three_field_spec("AND"))
    assert rtl
    run(tmp_path, rtl, """
module tb;reg clk=0,reset=1;wire[1:0]delta;wire[2:0]epsilon;wire zeta;integer n;
calendar_unit u(clk,reset,delta,epsilon,zeta);
task tick;begin #1;clk=1;#1;clk=0;end endtask
initial begin tick;reset=0;for(n=1;n<=48;n=n+1)begin tick;
if(delta!==(n%4)||epsilon!==((n/4)%6)||zeta!==((n/24)%2))$fatal(1,"conjunctive carry");end
$display("CHECKED");$finish;end endmodule
""")


@pytest.mark.parametrize("module", [bits, calendar])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr
