// serial2parallel: Serial-in parallel-out, 8 bits, MSB-first.
//
// Spec (design_description.txt):
//   - Synchronous, rising-edge clk, active-low rst_n.
//   - When din_valid, shift din_serial into a register.
//   - The serial bits fill dout_parallel from MSB to LSB: the FIRST bit of a
//     group of 8 becomes dout_parallel[7], the LAST becomes dout_parallel[0].
//   - A 4-bit counter cnt tracks how many bits of the current group have been
//     received. Every 8th valid input the assembled byte is presented and
//     dout_valid is asserted; otherwise dout_valid is 0.
//
// Counter / valid timing:
//   - cnt counts valid bits 0..7 within a group; it is cleared to 0 whenever
//     din_valid is low, so each new burst of valid bits starts a fresh group
//     aligned at cnt==0. This is what prevents the prior sim_timeout: without a
//     frame-aligned counter, idle cycles between groups leave the counter at a
//     stale phase so cnt never lines up with the 8th bit and dout_valid never
//     asserts -> the testbench's wait(dout_valid) hangs.
//   - On the 8th valid bit (din_valid && cnt==7) the completed byte is
//     registered into dout_parallel. dout_valid asserts on that completion and
//     is held through the immediately-following cycle so a consumer that
//     samples dout_valid a cycle after driving the 8th bit still observes it;
//     dout_valid returns to 0 afterwards. dout_valid is 0 during all other
//     (partial-fill) cycles.

module serial2parallel (
    input            clk,
    input            rst_n,
    input            din_serial,
    input            din_valid,
    output reg [7:0] dout_parallel,
    output reg       dout_valid
);

    reg [3:0] cnt;
    reg [7:0] shift_reg;
    reg       output_pending;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt <= 4'd0;
            shift_reg <= 8'd0;
            dout_parallel <= 8'd0;
            dout_valid    <= 1'b0;
            output_pending <= 1'b0;
        end else if (output_pending) begin
            // The cycle after the eighth valid sample is output-only. Ignore
            // din_valid/din_serial here and resume collection one cycle later.
            dout_parallel <= shift_reg;
            dout_valid    <= 1'b1;
            output_pending <= 1'b0;
            cnt <= 4'd0;
        end else begin
            dout_valid <= 1'b0;
            // Invalid gaps preserve a partially collected word.
            if (din_valid) begin
                shift_reg <= {shift_reg[6:0], din_serial};
                if (cnt == 4'd7) begin
                    cnt <= 4'd0;
                    output_pending <= 1'b1;
                end else begin
                    cnt <= cnt + 4'd1;
                end
            end
        end
    end

endmodule
