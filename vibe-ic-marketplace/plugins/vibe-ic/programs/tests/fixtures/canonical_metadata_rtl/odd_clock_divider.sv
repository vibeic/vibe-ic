// freq_divbyodd: Frequency divider that divides the input clock by an odd
// number NUM_DIV (default 5), producing a ~50% duty-cycle divided clock.
//
// Two counters track the two clock edges:
//   cnt1 increments on posedge clk, cnt2 increments on negedge clk;
//   each counts 0..NUM_DIV-1 and wraps.
// Two half-clocks are derived:
//   clk_div1 is high while cnt1 is in the first half of the period,
//   clk_div2 is high while cnt2 is in the first half of the period.
// Because cnt2 is driven on the falling edge, clk_div2 is the same waveform
// shifted by half a clock. OR-ing the two yields a clk/NUM_DIV clock whose
// high time is floor(NUM_DIV/2)+0.5 cycles -> ~50% duty for odd NUM_DIV.
//
// rst_n (active low) asynchronously initializes the counters and outputs.
module freq_divbyodd #(
    parameter NUM_DIV = 5
) (
    input  clk,
    input  rst_n,
    output clk_div
);

    reg [31:0] cnt1, cnt2;
    reg        clk_div1, clk_div2;

    // Decode the CURRENT counter value.  Nonblocking assignment semantics then
    // advance the counter and register the matching level on the same edge.
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt1 <= 32'd0;
            clk_div1 <= 1'b1;
        end else if (cnt1 == NUM_DIV - 1) begin
            cnt1 <= 32'd0;
            clk_div1 <= 1'b0;
        end else begin
            cnt1 <= cnt1 + 32'd1;
            clk_div1 <= (cnt1 < (NUM_DIV / 2));
        end
    end

    // The falling-edge phase follows the identical current-state rule.
    always @(negedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt2 <= 32'd0;
            clk_div2 <= 1'b1;
        end else if (cnt2 == NUM_DIV - 1) begin
            cnt2 <= 32'd0;
            clk_div2 <= 1'b0;
        end else begin
            cnt2 <= cnt2 + 32'd1;
            clk_div2 <= (cnt2 < (NUM_DIV / 2));
        end
    end

    // OR the posedge- and negedge-derived (half-cycle-shifted) clocks
    assign clk_div = clk_div1 | clk_div2;

endmodule
