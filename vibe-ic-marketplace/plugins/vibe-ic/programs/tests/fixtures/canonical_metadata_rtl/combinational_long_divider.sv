// div_16bit: 16-bit / 8-bit combinational restoring divider
// Dividend A[15:0], Divisor B[7:0]
// Outputs: result[15:0] = quotient, odd[15:0] = remainder
// Two always blocks per spec: first registers inputs, second performs division.
// Lesson applied: remainder register needs dividend_width+1 bits (N:0).

module div_16bit (
    input  wire [15:0] A,
    input  wire [7:0]  B,
    output reg  [15:0] result,
    output reg  [15:0] odd
);
    reg [15:0] a_reg;
    reg [7:0]  b_reg;

    // First always block: latch inputs (combinational)
    always @(A or B) begin
        a_reg = A;
        b_reg = B;
    end

    // Second always block: perform the division (combinational)
    integer i;
    reg [8:0]  remainder;   // needs width = divisor_width + 1 to hold shifted value
    reg [15:0] quotient;

    always @(A or B) begin
        remainder = 9'b0;
        quotient  = 16'b0;

        // Process all 16 bits of dividend MSB-first (shift-and-subtract)
        for (i = 15; i >= 0; i = i - 1) begin
            // Shift remainder left by 1 and bring in next dividend bit
            remainder = {remainder[7:0], A[i]};
            // Compare remainder with divisor
            if (remainder >= B) begin
                remainder = remainder - B;
                quotient[i] = 1'b1;
            end else begin
                quotient[i] = 1'b0;
            end
        end

        result = quotient;
        odd    = {7'b0, remainder};
    end
endmodule
