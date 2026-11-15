// multi_pipe_8bit: unsigned 8x8 multiplier, pipelined.
// Spec-literal structure: partial products are combinational WIRES (temp[]),
// grouped partial SUMS are registered (sum[3:0]), and the final product is a
// registered accumulate (mul_out_reg). The enable is shifted through a 3-deep
// register so mul_en_out lines up with the cycle mul_out is valid.
module multi_pipe_8bit #(parameter size = 8)(
    input                   clk,
    input                   rst_n,
    input                   mul_en_in,
    input      [size-1:0]   mul_a,
    input      [size-1:0]   mul_b,
    output                  mul_en_out,
    output     [size*2-1:0] mul_out
);
    reg [2:0] mul_en_out_reg;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) mul_en_out_reg <= 3'b0;
        else        mul_en_out_reg <= {mul_en_out_reg[1:0], mul_en_in};

    assign mul_en_out = mul_en_out_reg[2];

    reg [size-1:0] mul_a_reg, mul_b_reg;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin mul_a_reg <= 'd0; mul_b_reg <= 'd0; end
        else if (mul_en_in) begin
            mul_a_reg <= mul_a;
            mul_b_reg <= mul_b;
        end

    wire [size*2-1:0] temp [size-1:0];
    genvar i;
    generate
        for (i = 0; i < size; i = i + 1) begin : gp
            assign temp[i] = mul_b_reg[i] ? ({{size{1'b0}}, mul_a_reg} << i) : 'd0;
        end
    endgenerate

    reg [size*2-1:0] sum [3:0];
    always @(posedge clk or negedge rst_n)
        if (!rst_n) begin sum[0]<='d0; sum[1]<='d0; sum[2]<='d0; sum[3]<='d0; end
        else begin
            sum[0] <= temp[0] + temp[1];
            sum[1] <= temp[2] + temp[3];
            sum[2] <= temp[4] + temp[5];
            sum[3] <= temp[6] + temp[7];
        end

    reg [size*2-1:0] mul_out_reg;
    always @(posedge clk or negedge rst_n)
        if (!rst_n) mul_out_reg <= 'd0;
        else        mul_out_reg <= sum[0] + sum[1] + sum[2] + sum[3];

    assign mul_out = mul_en_out ? mul_out_reg : 'd0;
endmodule
