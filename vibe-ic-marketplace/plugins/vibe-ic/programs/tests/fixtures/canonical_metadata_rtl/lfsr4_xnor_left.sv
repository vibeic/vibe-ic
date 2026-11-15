// 4-bit Fibonacci-style XNOR-feedback LFSR.
// The prompt specifies synchronous active-high reset: out changes only at clk.
module LFSR (
    input clk,
    input rst,
    output reg [3:0] out
);
    wire feedback = ~(out[3] ^ out[2]);
    always @(posedge clk) begin
        if (rst)
            out <= 4'b0000;
        else
            out <= {out[2:0], feedback};
    end
endmodule
