// parallel2serial: 4-bit parallel-in, serial-out, MSB-first.
//
// Spec (design_description.txt):
//   - Synchronous, rising-edge clk, active-low rst_n.
//   - Every four bits of the parallel input d are emitted one bit per cycle on
//     dout, MSB first. valid_out=1 marks the cycle in which the MSB of a fresh
//     d is on dout; the remaining three bits follow on the next three cycles.
//   - A 2-bit counter cnt runs 0..3. When cnt==3 the module loads the data
//     register with d, clears cnt, and asserts valid_out. Otherwise it
//     increments cnt, deasserts valid_out, and rotates data left (MSB->LSB).
//
// dout IS COMBINATIONAL — the current MSB of the shifting data register:
//     assign dout = data[3];
// The spec states "The most significant bit of the parallel input is assigned
// to the serial output (dout)" as a STANDING assignment, and separately
// enumerates ONLY data, cnt and valid as the signals updated on the clock edge.
// dout is not among the registered signals, so it is a continuous assign.
// Registering dout (dout <= data[3]) would delay every serial bit by one cycle
// and mismatch the testbench from the very first valid word (observed r8 mode:
// dout one cycle late, ~97/100 vectors wrong).

module parallel2serial (
    input            clk,
    input            rst_n,
    input      [3:0] d,
    output reg       valid_out,
    output           dout
);

    reg [3:0] data;
    reg [1:0] cnt;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt       <= 2'd0;
            data      <= 4'd0;
            valid_out <= 1'b0;
        end else if (cnt == 2'd3) begin
            data      <= d;
            cnt       <= 2'd0;
            valid_out <= 1'b1;
        end else begin
            cnt       <= cnt + 2'd1;
            valid_out <= 1'b0;
            data      <= {data[2:0], data[3]};
        end
    end

    // Combinational serial output: the current MSB of the shifting register.
    assign dout = data[3];

endmodule
