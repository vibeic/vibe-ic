// pulse_detect: Detects a sampled 0->1->0 pulse over 3 cycles.
// Spec example: data_in=01010 -> data_out=00101
// Output = 1 at the END cycle of the exact three-sample sequence 0,1,0.
// Both state transition and output generation live in the specified
// clocked/reset block, so data_out cannot glitch between sampled input cycles.

module pulse_detect (
    input      clk,
    input      rst_n,
    input      data_in,
    output reg data_out
);

    // Prefix state records only input samples actually observed after reset.
    // This prevents reset from manufacturing the leading zero of a pulse,
    // while retaining a real trailing zero for overlapping 0,1,0,1,0 pulses.
    localparam ST_EMPTY    = 2'b00;
    localparam ST_ZERO     = 2'b01;
    localparam ST_ZERO_ONE = 2'b10;

    reg [1:0] state;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state    <= ST_EMPTY;
            data_out <= 1'b0;
        end else begin
            data_out <= (state == ST_ZERO_ONE) && !data_in;
            case (state)
                ST_EMPTY:
                    state <= data_in ? ST_EMPTY : ST_ZERO;
                ST_ZERO:
                    state <= data_in ? ST_ZERO_ONE : ST_ZERO;
                ST_ZERO_ONE:
                    state <= data_in ? ST_EMPTY : ST_ZERO;
                default:
                    state <= ST_EMPTY;
            endcase
        end
    end

endmodule
