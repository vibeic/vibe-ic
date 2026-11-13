"""Explicit combinational and grid facts, authored as development inputs."""
import shutil
import subprocess
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import comb_gate_synth as gates
import conway_2d_synth as grid

def simulate(tmp_path, rtl, body):
    compiler = shutil.which("iverilog")
    assert compiler, "native Icarus is required for these development checks"
    src = tmp_path / "case.sv"
    src.write_text(rtl + "\nmodule tb;\n" + body + "\nendmodule\n")
    out = tmp_path / "sim"
    subprocess.run([compiler, "-g2012", "-s", "tb", "-o", str(out), str(src)],
                   capture_output=True, text=True, check=True)
    run = subprocess.run(["vvp", str(out)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "CHECKED" in run.stdout


def test_reduction_fan_in_must_match_the_input_width():
    text = ("first: output of a 3-input AND gate\n"
            "second: output of a 3-input OR gate\n")
    assert gates._gate_bank(text, [("sample", 7)],
                            [("first", 1), ("second", 1)], "circuit_unit") is None


def test_two_equations_are_not_silently_reduced_to_the_first():
    assert gates._boolean_equation("Boolean function y = a & b\nBoolean function y = a | b\n",
                                   [("a", 1), ("b", 1)], [("y", 1)], "circuit_unit") is None


def grid_brief(control):
    return ("Two-dimensional 3x4 toroidal grid of cells, Moore neighborhood, "
            "row-major packing, B3/S23. Advance one timestep every clock cycle. "
            + control + "\n- input clk\n- input load\n"
            "- input data (12 bits)\n- output q (12 bits)\n")


def test_grid_clock_and_load_are_input_facts():
    assert grid.synth(grid_brief("")) is None


def test_grid_conflicting_rules_decline():
    assert grid.synth(grid_brief("Rising edge clock. Load high copies data. B36/S23.")) is None


@pytest.mark.parametrize("clock", ["Rising edge clock.", "Positive edge of the clock.", "posedge clk."])
def test_grid_rule_and_geometry_remain_executable(tmp_path, clock):
    rtl = grid.synth(grid_brief(clock + " Load high copies data."), "circuit_unit")
    assert rtl
    initial = 0b000000110010
    expected = 0
    for row in range(3):
        for col in range(4):
            neighbors = sum((initial >> (((row+dr) % 3)*4+(col+dc) % 4)) & 1
                            for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc)
            alive = (initial >> (row*4+col)) & 1
            expected |= int(neighbors == 3 or alive and neighbors == 2) << (row*4+col)
    assert expected and expected != initial
    simulate(tmp_path, rtl, f"""
reg clk=0,load=1; reg [11:0] data=12'd{initial}; wire [11:0] q;
circuit_unit d(clk,load,data,q);
initial begin #1; clk=1; #1;
if(q!==12'd{initial}) $fatal(1,"load"); clk=0; load=0; #1; clk=1; #1;
if(q!==12'd{expected}) $fatal(1,"grid update"); $display("CHECKED"); $finish; end
""")


def test_reduction_gate_bank_retains_its_formula(tmp_path):
    text = "both: output of a 3-input AND gate\nany: output of a 3-input OR gate\n"
    rtl = gates._gate_bank(text, [("sample", 3)], [("both", 1), ("any", 1)], "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg [2:0] sample;wire both,any;integer n;
circuit_unit u(sample,both,any);
initial begin for(n=0;n<8;n=n+1)begin sample=n;#1;
if(both!==(&sample) || any!==(sample!=0))$fatal(1,"gate bank");end
$display("CHECKED");$finish;end
""")


def test_unique_boolean_equation_retains_its_formula(tmp_path):
    rtl = gates._boolean_equation("Boolean function y = a ^ b", [("a", 1), ("b", 1)],
                                  [("y", 1)], "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg a,b;wire y;integer n;circuit_unit u(a,b,y);
initial begin for(n=0;n<4;n=n+1)begin {a,b}=n;#1;
if(y!==(a^b))$fatal(1,"equation");end
$display("CHECKED");$finish;end
""")


@pytest.mark.parametrize("module", [gates, grid])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr


@pytest.mark.parametrize("expression", ["(~left) & right", "left & (~right)"])
def test_complete_equation_supplies_gate_input_transform(tmp_path, expression):
    text = ("The module implements an AND gate with an input inversion.\n"
            f"The complete Boolean function result = {expression}.\n"
            "module circuit_unit(input left,input right,output result);\nendmodule\n")
    rtl = gates.synth(text, "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, f"""
reg left,right;wire result;integer n;circuit_unit u(left,right,result);
initial begin for(n=0;n<4;n=n+1)begin {{left,right}}=n;#1;
if(result!==({expression}))$fatal(1,"input transform");end
$display("CHECKED");$finish;end
""")


def test_conflicting_equations_do_not_fall_back_to_a_gate_label():
    text = ("The module implements an AND gate. Boolean function result = left & right.\n"
            "Boolean function result = left | right.\n"
            "module circuit_unit(input left,input right,output result);\nendmodule\n")
    assert gates.synth(text) is None


def test_grid_load_action_is_not_inferred_from_ignored_data():
    text = grid_brief("Rising edge clock. When load is low, data is copied to q; "
                      "when load is high, data is ignored and the rule advances.")
    assert grid.synth(text) is None


@pytest.mark.parametrize("polarity,accepted", [("high", True), ("low", False)])
def test_grid_explicit_synchronous_load_clause(polarity, accepted):
    text = grid_brief("Positive edge clock. Load: Loads data into q at the next "
                      f"clock edge, for loading initial state. Active {polarity} synchronous.")
    assert (grid.synth(text) is not None) is accepted


@pytest.mark.parametrize("clock", ["Negative edge of the clock.", "negedge clk."])
def test_unrelated_load_edge_does_not_supply_clock_edge(clock):
    text = grid_brief(clock + " The positive edge of load must not update q. "
                      "Load high copies data.")
    assert grid.synth(text) is None
