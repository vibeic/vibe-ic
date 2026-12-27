"""The slew census resolves native report ports and pins without dropping rows."""
from pathlib import Path
import shutil
import subprocess

import pytest

from _postroute_fanout_fixture import write_fixture


@pytest.mark.parametrize("network", ["plain_net", "rounded_net", "escaped_net", "hierarchical"])
@pytest.mark.parametrize("stale_pin", [False, True])
def test_native_slew_census_resolves_ports_and_refuses_unresolved_pins(tmp_path, stale_pin, network):
    tool = shutil.which("openroad")
    if tool is None:
        pytest.skip("native OpenROAD required")
    write_fixture(tmp_path, 2, False)
    design = tmp_path / "input.def"
    design.write_text(design.read_text().replace("- input + NET input", "- input + NET feed")
                      .replace("- input ( PIN input )", "- feed ( PIN input )"))
    if network == "escaped_net":
        design.write_text(design.read_text().replace("hot", r"u_core.words\[1\]\[9\]"))
    expected_net = r"u_core.words\[1\]\[9\]" if network == "escaped_net" else "hot"
    load = "read_def input.def\n"
    port, driver, input_net = "input", "driver", "feed"
    if network == "hierarchical":
        (tmp_path / "input.v").write_text("""module child(input A, output Z0, Z1);
wire hot;
allowed driver(.A(A), .Z(hot));
allowed load0(.A(hot), .Z(Z0));
allowed load1(.A(hot), .Z(Z1));
endmodule
module neutral(input input_port, output out0, out1);
child b(.A(input_port), .Z0(out0), .Z1(out1));
endmodule
""")
        load = "read_verilog input.v\nlink_design neutral -hier\n"
        port, driver, input_net, expected_net = "input_port", "b/driver", "input_port", "b/hot"
    helper = (Path(__file__).parents[1] / "librelane_plugins/librelane_plugin_vibeic/"
              "bounded_drive_strength.tcl")
    script = tmp_path / "census.tcl"
    # A 0.001 violation rounds to negative zero in the native report.
    transition = "0.051" if network == "rounded_net" else "1"
    script.write_text("""set_thread_count 1
read_lef cells.lef
read_liberty cells.lib
""" + load + f"set input_port {port}\n" + """set ::block [ord::get_db_block]
set ::env(STEP_DIR) [file dirname [info script]]
set_input_transition """ + transition + """ [get_ports $input_port]
set_max_transition 0.05 [current_design]
""" + f"source {{{helper}}}\nset stale_pin {int(stale_pin)}\nset expected_net {{{expected_net}}}\nset input_net {{{input_net}}}\nset driver {{{driver}}}\n" + r'''
if {$stale_pin} {
    rename report_check_types native_report_check_types
    proc report_check_types {args} {
        uplevel 1 [list native_report_check_types {*}$args]
        sta::delete_instance $::driver
    }
    if {![catch {vic_slew_violating_nets observed} message]} {
        error "unresolved report pin was accepted"
    }
    if {![string match "PRR_BOUNDED_STRENGTH_PIN_UNRESOLVED:*" $message]} {
        error "wrong refusal: $message"
    }
    puts "UNRESOLVED_REFUSED $message"
} else {
    set counts [vic_slew_violating_nets observed]
    if {![dict exists $counts $input_net] || [dict get $counts $input_net] == 0} {
        error "input port violation was not resolved to its different net name: $counts"
    }
    if {![dict exists $counts $expected_net] || [dict get $counts $expected_net] == 0} {
        error "internal pin violation was not retained: $counts"
    }
    if {$input_net ne "input" && [dict exists $counts input]} {error "port name was mistaken for a net: $counts"}
    set file [open "$::env(STEP_DIR)/bounded_strength_observed.rpt"]
    set native_report [read $file]
    close $file
    set expected [regexp -all -line {^.*\(VIOLATED\).*$} $native_report]
    set observed 0
    dict for {name count} $counts {incr observed $count}
    if {$observed != $expected} {
        error "census dropped report rows: $observed != $expected"
    }
    puts "CENSUS_OK $observed $counts"
}
exit
''')
    result = subprocess.run([tool, "-exit", "-no_splash", str(script)], cwd=tmp_path,
                            capture_output=True, text=True, timeout=60)
    output = result.stdout + result.stderr
    (tmp_path / "native.log").write_text(output)
    assert result.returncode == 0, output
    report = (tmp_path / "bounded_strength_observed.rpt").read_text()
    if network == "rounded_net":
        assert any(line.split() and line.split()[0] == port and line.split()[-2:] == ["-0.00", "(VIOLATED)"]
                   for line in report.splitlines()), report
    assert any(line.split()[0] == port and "(VIOLATED)" in line
               for line in report.splitlines() if line.split()), report
    assert any(line.split()[0] == driver + "/Z" and "(VIOLATED)" in line
               for line in report.splitlines() if line.split()), report
    assert ("UNRESOLVED_REFUSED" if stale_pin else "CENSUS_OK") in output, output
