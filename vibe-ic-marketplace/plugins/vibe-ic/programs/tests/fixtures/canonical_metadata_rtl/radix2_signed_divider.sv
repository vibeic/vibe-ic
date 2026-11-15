// radix2_div - simplified radix-2 signed/unsigned 8-bit divider
// result[15:8] = remainder, result[7:0] = quotient
module radix2_div (
    input             clk,
    input             rst,        // active-high reset
    input             sign,       // 1 = signed, 0 = unsigned
    input      [7:0]  dividend,
    input      [7:0]  divisor,
    input             opn_valid,
    input             res_ready,  // result consumed when res_valid & res_ready
    output reg        res_valid,
    output reg [15:0] result
);

    // Latched operands (captured when a request is accepted). Registering the
    // inputs removes any same-edge combinational race on abs() at capture time.
    reg  [7:0] dividend_r;
    reg  [7:0] divisor_r;
    reg        sign_r;
    reg        dividend_sign;   // sign of original dividend
    reg        quotient_sign;   // dividend_sign ^ divisor_sign

    // Working registers.
    reg  [8:0] rem;             // 9-bit remainder accumulator
    reg  [7:0] quo;             // quotient
    reg  [8:0] abs_divisor_r;   // magnitude of divisor (9-bit, MSB 0)

    reg  [8:0] cnt;             // shifting counter; bit[8] => 8 iterations done
    reg        start_cnt;
    reg        loading;         // one-cycle load state between capture and iterate

    // Absolute values derived from the LATCHED operands.
    wire [7:0] abs_dividend = (sign_r & dividend_r[7]) ? (~dividend_r + 8'd1) : dividend_r;
    wire [7:0] abs_divisor  = (sign_r & divisor_r[7])  ? (~divisor_r  + 8'd1) : divisor_r;

    // Radix-2 shift-subtract iteration (combinational).
    wire [8:0] rem_pre  = { rem[7:0], quo[7] };
    wire       q_bit    = (rem_pre >= abs_divisor_r);
    wire [8:0] rem_next = q_bit ? (rem_pre - abs_divisor_r) : rem_pre;
    wire [7:0] quo_next = { quo[6:0], q_bit };

    always @(posedge clk) begin
        if (rst) begin
            res_valid     <= 1'b0;
            start_cnt     <= 1'b0;
            loading       <= 1'b0;
            cnt           <= 9'd0;
            rem           <= 9'd0;
            quo           <= 8'd0;
            abs_divisor_r <= 9'd0;
            result        <= 16'd0;
            dividend_r    <= 8'd0;
            divisor_r     <= 8'd0;
            sign_r        <= 1'b0;
            dividend_sign <= 1'b0;
            quotient_sign <= 1'b0;
        end else begin
            // Clear res_valid once the result has been consumed.
            if (res_valid && res_ready)
                res_valid <= 1'b0;

            if (opn_valid && !res_valid) begin
                // Accept request: latch raw operands. Compute happens next cycle
                // from the registered values (no combinational race on abs()).
                dividend_r <= dividend;
                divisor_r  <= divisor;
                sign_r     <= sign;
                start_cnt  <= 1'b0;
                cnt        <= 9'd0;
                loading    <= 1'b1;
            end else if (loading) begin
                // Initialize the division from the latched, now-stable operands.
                rem           <= 9'd0;
                quo           <= abs_dividend;
                abs_divisor_r <= { 1'b0, abs_divisor };
                dividend_sign <= sign_r & dividend_r[7];
                quotient_sign <= sign_r & (dividend_r[7] ^ divisor_r[7]);
                cnt           <= 9'd1;
                start_cnt     <= 1'b1;
                loading       <= 1'b0;
            end else if (start_cnt) begin
                if (cnt[8]) begin
                    // 8 iterations complete: finalize with proper signs.
                    start_cnt <= 1'b0;
                    cnt       <= 9'd0;
                    begin : finalize
                        reg [7:0] q_final;
                        reg [7:0] r_final;
                        q_final = quotient_sign ? (~quo[7:0] + 8'd1) : quo[7:0];
                        r_final = dividend_sign ? (~rem[7:0] + 8'd1) : rem[7:0];
                        result    <= { r_final, q_final };
                        res_valid <= 1'b1;
                    end
                end else begin
                    cnt <= cnt << 1;
                    rem <= rem_next;
                    quo <= quo_next;
                end
            end
        end
    end

endmodule
