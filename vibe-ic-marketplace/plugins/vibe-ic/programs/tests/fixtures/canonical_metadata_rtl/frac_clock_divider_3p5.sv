// freq_divbyfrac: Fractional frequency divider, 3.5x, double-edge technique.
//
// MUL2_DIV_CLK = 2 * 3.5 = 7. A counter counts source-clock cycles 0..6 and
// wraps. Two intermediate clocks are built from the counter: one registered on
// the rising edge (clk_div_posedge) and one registered on the falling edge
// (clk_div_negedge), i.e. phase-shifted by half a source-clock period. Because
// the 7-count window spans exactly two 3.5-cycle output periods, each
// intermediate clock carries the two uneven (4- and 3-cycle) sub-periods. The
// final output is the logical OR of the two half-period-shifted intermediate
// clocks, which evens out the duty cycle into a uniform 3.5x divided clock.

module freq_divbyfrac (
    input  clk,
    input  rst_n,
    output clk_div
);

    localparam MUL2_DIV_CLK = 7;

    reg [2:0] cnt;
    reg       clk_div_posedge;
    reg       clk_div_negedge;

    // Source-clock counter: 0..6, wraps at MUL2_DIV_CLK-1.
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            cnt <= 3'd0;
        else if (cnt == MUL2_DIV_CLK - 1)
            cnt <= 3'd0;
        else
            cnt <= cnt + 3'd1;
    end

    // Intermediate clock generated on the rising edge of the source clock.
    // High during the counts that open each of the two uneven sub-periods.
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            clk_div_posedge <= 1'b0;
        else if (cnt == 3'd0 || cnt == 3'd4)
            clk_div_posedge <= 1'b1;
        else
            clk_div_posedge <= 1'b0;
    end

    // Same waveform advanced by half a source-clock period, generated on the
    // falling edge of the source clock.
    always @(negedge clk or negedge rst_n) begin
        if (!rst_n)
            clk_div_negedge <= 1'b0;
        else if (cnt == 3'd1 || cnt == 3'd4)
            clk_div_negedge <= 1'b1;
        else
            clk_div_negedge <= 1'b0;
    end

    // OR the two half-period-shifted intermediate clocks.
    assign clk_div = clk_div_posedge | clk_div_negedge;

endmodule
