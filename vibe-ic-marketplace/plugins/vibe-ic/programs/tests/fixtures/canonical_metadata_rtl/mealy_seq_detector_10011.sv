// fsm: Mealy FSM detecting the serial bit pattern 10011 on IN, with overlap.
// The spec is explicit that this is a MEALY machine: MATCH is asserted
// COMBINATIONALLY in the SAME cycle as the fifth bit (the last IN=1 that
// completes 10011) — never registered a cycle late. The state holds the longest
// matched prefix of 10011; on the completing input the machine overlaps back to
// the "matched 1" state, so a continuous 100110011 stream fires MATCH at the
// 5th and 9th bits. Async active-high RST clears the machine.
module fsm(
    input      IN,
    input      CLK,
    input      RST,
    output reg MATCH
);
    localparam S0 = 3'd0, // matched ""
               S1 = 3'd1, // matched "1"
               S2 = 3'd2, // matched "10"
               S3 = 3'd3, // matched "100"
               S4 = 3'd4; // matched "1001"
    reg [2:0] state, next_state;

    always @(posedge CLK or posedge RST) begin
        if (RST) state <= S0;
        else     state <= next_state;
    end

    always @(*) begin
        case (state)
            S0: next_state = IN ? S1 : S0;
            S1: next_state = IN ? S1 : S2;
            S2: next_state = IN ? S1 : S3;
            S3: next_state = IN ? S4 : S0;
            S4: next_state = IN ? S1 : S2;
            default: next_state = S0;
        endcase
    end

    // Mealy output: combinational, same cycle as the completing 5th bit.
    always @(*) begin
        if (RST)                    MATCH = 1'b0;
        else if (state == S4 && IN) MATCH = 1'b1;
        else                        MATCH = 1'b0;
    end
endmodule
