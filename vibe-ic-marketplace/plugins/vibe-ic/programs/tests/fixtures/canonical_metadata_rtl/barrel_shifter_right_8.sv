// barrel_shifter: 8-bit logical shift-RIGHT by ctrl[2:0], zero-fill.
// The prompt requires every 4/2/1 stage to be built from instantiated 2:1 muxes,
// so the structural hierarchy is part of the emitted contract.
module mux2X1 (
    input  in0,
    input  in1,
    input  sel,
    output out
);
    assign out = sel ? in1 : in0;
endmodule

module barrel_shifter(
    input  [7:0] in,
    input  [2:0] ctrl,
    output [7:0] out
);
    wire [7:0] shift_by_4 = {4'b0000, in[7:4]};
    wire [7:0] stage_4;
    wire [7:0] shift_by_2 = {2'b00, stage_4[7:2]};
    wire [7:0] stage_2;
    wire [7:0] shift_by_1 = {1'b0, stage_2[7:1]};

    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : gen_stage_muxes
            mux2X1 u_shift_4 (
                .in0(in[i]), .in1(shift_by_4[i]),
                .sel(ctrl[2]), .out(stage_4[i])
            );
            mux2X1 u_shift_2 (
                .in0(stage_4[i]), .in1(shift_by_2[i]),
                .sel(ctrl[1]), .out(stage_2[i])
            );
            mux2X1 u_shift_1 (
                .in0(stage_2[i]), .in1(shift_by_1[i]),
                .sel(ctrl[0]), .out(out[i])
            );
        end
    endgenerate
endmodule
