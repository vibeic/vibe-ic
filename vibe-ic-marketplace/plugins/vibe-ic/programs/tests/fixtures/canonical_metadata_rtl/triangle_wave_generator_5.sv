// signal_generator: 5-bit triangle wave, 0..31..0.
// Two-state ramp. At each extreme the state flips WITHOUT stepping wave that
// cycle (mutually-exclusive if/else), so the peak (31) and trough (0) are held
// one cycle — the non-overflowing reading of "increment by 1; if it reaches 31
// transition". Reset clears state and wave to 0.
module signal_generator(
    input            clk,
    input            rst_n,
    output reg [4:0] wave
);
    reg [1:0] state;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state <= 2'b0;
            wave  <= 5'b0;
        end else begin
            case (state)
                2'b00: begin
                    if (wave == 5'b11111) state <= 2'b01;
                    else                  wave  <= wave + 1'b1;
                end
                2'b01: begin
                    if (wave == 5'b00000) state <= 2'b00;
                    else                  wave  <= wave - 1'b1;
                end
                default: state <= 2'b00;
            endcase
        end
    end
endmodule
