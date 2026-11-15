"""Native odd-divider parameter and declared phase behavior."""
import pytest

import counter_advanced_synth as counter
import deterministic_emit_chain as chain
from test_public_arithmetic_and_clock_contracts import native, odd_prompt


@pytest.mark.parametrize("phase,divisor", [("pre", 5), ("pre", 11),
                                          ("post", 5), ("post", 11)])
def test_counter_producer_obeys_parameter_and_declared_edge(tmp_path, phase, divisor):
    prompt = odd_prompt(phase, default=5, module="edge_unit")
    kind, rtl, rejected = chain.try_emit_ex(prompt, top="edge_unit")
    assert kind == "counter_advanced" and rtl, rejected
    post = int(phase == "post")
    native(tmp_path, rtl, f'''`timescale 1ns/1ps
module check;
reg clk=0,rst_n=1; wire q;
integer rising=0,falling=0,k; reg high_r=1,high_f=1;
edge_unit #(.NUM_DIV({divisor})) d(clk,rst_n,q);
initial begin
 #1; rst_n=0; #1; if(q!==1) $fatal(1,"async reset"); rst_n=1;
 for(k=0;k<{8 * divisor};k=k+1) begin
  #4; clk=~clk;
  if(clk) begin
   if({post}) begin rising=(rising+1)%{divisor}; high_r=(rising<{divisor // 2}); end
   else begin high_r=(rising<{divisor // 2}); rising=(rising+1)%{divisor}; end
  end else begin
   if({post}) begin falling=(falling+1)%{divisor}; high_f=(falling<{divisor // 2}); end
   else begin high_f=(falling<{divisor // 2}); falling=(falling+1)%{divisor}; end
  end
  #1; if(q!==(high_r|high_f))
   $fatal(1,"phase/parameter edge=%0d actual=%b expected=%b",k,q,high_r|high_f);
 end
 $display("CHECK_PASS"); $finish;
end
endmodule''')



def test_explicit_odd_counter_width_is_retained(tmp_path):
    prompt = odd_prompt("pre", default=7, module="storage_unit")
    prompt += "Each phase uses a 6-bit counter.\n"
    rtl = counter.synth(prompt, top="storage_unit")
    assert rtl
    native(tmp_path, rtl, '''module check;
reg clk=0,rst_n=1; wire q; storage_unit d(clk,rst_n,q);
initial begin
 if($bits(d.cnt1)!=6 || $bits(d.cnt2)!=6) $fatal(1,"declared width lost");
 $display("CHECK_PASS"); $finish;
end endmodule''')


@pytest.mark.parametrize("width_clause", [
    "Each phase uses a 2-bit counter.",
    "Each phase uses a 6-bit counter. Each phase uses an 8-bit counter.",
])
def test_incompatible_counter_storage_declines(width_clause):
    prompt = odd_prompt("pre", default=7, module="storage_unit") + width_clause
    assert counter.synth(prompt, top="storage_unit") is None
    assert chain.try_emit_ex(prompt, top="storage_unit")[1] is None



@pytest.mark.parametrize("suffix", [
    "Decode the current counter value before incrementing; output is low on the counter wrap edge.",
    "The output never starts a new high interval when its counter wraps to 0.",
])
def test_counter_does_not_emit_for_conflicting_or_negated_phase(suffix):
    assert counter.synth(odd_prompt("post") + suffix) is None
