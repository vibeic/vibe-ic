// asyn_fifo: Asynchronous FIFO with gray-code CDC pointers (Cummings-style).
//
// Design notes:
//   - Binary pointers are (clog2(DEPTH)+1) bits: the extra MSB distinguishes
//     full from empty. The low clog2(DEPTH) bits are the RAM address.
//   - Binary and Gray pointers are registered from the same accepted next
//     position. Local full/empty protection therefore accounts for every
//     completed access without permitting a one-cycle overflow/underflow.
//   - Write gray pointer is 2-FF synchronized into the rclk domain (wptr_syn);
//     read gray pointer is 2-FF synchronized into the wclk domain (rptr_syn).
//   - Read data is REGISTERED (spec: dual_port_RAM has 'output reg rdata'),
//     updated only when the read is enabled (renc), so rdata holds while empty.
//   - Active-low resets wrstn / rrstn.

// ==================================================================
// Dual-port RAM submodule
// ==================================================================
module dual_port_RAM #(
    parameter DEPTH = 16,
    parameter WIDTH = 8
)(
    input  wire                     wclk,
    input  wire                     wenc,
    input  wire [$clog2(DEPTH)-1:0] waddr,
    input  wire [WIDTH-1:0]         wdata,
    input  wire                     rclk,
    input  wire                     renc,
    input  wire [$clog2(DEPTH)-1:0] raddr,
    output reg  [WIDTH-1:0]         rdata
);

    reg [WIDTH-1:0] RAM_MEM [0:DEPTH-1];

    // Synchronous write
    always @(posedge wclk) begin
        if (wenc)
            RAM_MEM[waddr] <= wdata;
    end

    // Synchronous (registered) read
    always @(posedge rclk) begin
        if (renc)
            rdata <= RAM_MEM[raddr];
    end

endmodule


// ==================================================================
// Asynchronous FIFO top
// ==================================================================
module asyn_fifo #(
    parameter WIDTH = 8,
    parameter DEPTH = 16
)(
    input  wire             wclk,
    input  wire             rclk,
    input  wire             wrstn,
    input  wire             rrstn,
    input  wire             winc,
    input  wire             rinc,
    input  wire [WIDTH-1:0] wdata,
    output wire             wfull,
    output wire             rempty,
    output wire [WIDTH-1:0] rdata
);

    localparam PW = $clog2(DEPTH) + 1;  // pointer width (extra MSB)
    localparam AW = $clog2(DEPTH);      // RAM address width

    // Binary and gray pointers
    reg [PW-1:0] waddr_bin, wptr;
    reg [PW-1:0] raddr_bin, rptr;

    // 2-FF synchronizers
    reg [PW-1:0] rptr_b0, rptr_b1;      // read gray -> write domain
    reg [PW-1:0] wptr_b0, wptr_b1;      // write gray -> read domain
    wire [PW-1:0] rptr_syn = rptr_b1;
    wire [PW-1:0] wptr_syn = wptr_b1;

    // Effective enables (blocked when full / empty)
    wire wen = winc & ~wfull;
    wire ren = rinc & ~rempty;

    // RAM addresses: low AW bits of the binary pointers
    wire [AW-1:0] waddr = waddr_bin[AW-1:0];
    wire [AW-1:0] raddr = raddr_bin[AW-1:0];

    // Binary -> Gray
    function automatic [PW-1:0] bin2gray;
        input [PW-1:0] b;
        bin2gray = b ^ (b >> 1);
    endfunction

    // ------------------------------------------------------------------
    // Dual-port RAM
    // ------------------------------------------------------------------
    dual_port_RAM #(.DEPTH(DEPTH), .WIDTH(WIDTH)) dual_port_RAM (
        .wclk  (wclk),
        .wenc  (wen),
        .waddr (waddr),
        .wdata (wdata),
        .rclk  (rclk),
        .renc  (ren),
        .raddr (raddr),
        .rdata (rdata)
    );

    // ------------------------------------------------------------------
    // Write controller (wclk domain)
    // Binary and Gray pointers advance together for each accepted write.
    // ------------------------------------------------------------------
    always @(posedge wclk or negedge wrstn) begin
        if (!wrstn) begin
            waddr_bin <= {PW{1'b0}};
            wptr      <= {PW{1'b0}};
        end else begin
            waddr_bin <= waddr_bin + wen;
            wptr      <= bin2gray(waddr_bin + wen);
        end
    end

    // ------------------------------------------------------------------
    // Read controller (rclk domain)
    // ------------------------------------------------------------------
    always @(posedge rclk or negedge rrstn) begin
        if (!rrstn) begin
            raddr_bin <= {PW{1'b0}};
            rptr      <= {PW{1'b0}};
        end else begin
            raddr_bin <= raddr_bin + ren;
            rptr      <= bin2gray(raddr_bin + ren);
        end
    end

    // ------------------------------------------------------------------
    // Read-pointer synchronizer (into wclk domain)
    // ------------------------------------------------------------------
    always @(posedge wclk or negedge wrstn) begin
        if (!wrstn) begin
            rptr_b0 <= {PW{1'b0}};
            rptr_b1 <= {PW{1'b0}};
        end else begin
            rptr_b0 <= rptr;
            rptr_b1 <= rptr_b0;
        end
    end

    // ------------------------------------------------------------------
    // Write-pointer synchronizer (into rclk domain)
    // ------------------------------------------------------------------
    always @(posedge rclk or negedge rrstn) begin
        if (!rrstn) begin
            wptr_b0 <= {PW{1'b0}};
            wptr_b1 <= {PW{1'b0}};
        end else begin
            wptr_b0 <= wptr;
            wptr_b1 <= wptr_b0;
        end
    end

    // ------------------------------------------------------------------
    // Full / Empty
    //   full  : write gray == read gray with the top two bits inverted
    //   empty : read gray == synchronized write gray
    // ------------------------------------------------------------------
    assign wfull  = (wptr == (rptr_syn ^ ({PW{1'b1}} << (PW-2))));
    assign rempty = (rptr == wptr_syn);

endmodule
