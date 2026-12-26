// Native self-test stimulus for a registered-read, full-capacity FIFO.
// Bind only the public pins. Active-high requests are accepted on rising
// edges when !full / !empty. A joint active-low reset flushes both domains.
// No assumption about the number of synchronizer stages or idle read data.
`timescale 1ns/1ps
module dual_clock_fifo_tb #(
    parameter integer DEPTH = 0, WIDTH = 0, WRITE_HALF = 3, READ_HALF = 5
)(
    output reg write_clk, read_clk, reset_n, put, get,
    output reg [WIDTH-1:0] item,
    input wire full, empty,
    input wire [WIDTH-1:0] head
);
    integer sent, received;
    reg [WIDTH-1:0] expected [0:DEPTH-1];
    reg [WIDTH-1:0] next_word;

    // Separate domains by 10 ps so no two transfer observations race.
    initial begin
        write_clk = 0;
        forever #(WRITE_HALF) write_clk = ~write_clk;
    end
    initial begin
        read_clk = 0;
        #0.010;
        forever #(READ_HALF) read_clk = ~read_clk;
    end
    always @(posedge write_clk) if (reset_n && put) begin
        if (full === 1'b0) begin
            if (sent - received >= DEPTH) $fatal(1, "FIFO_OVERFLOW");
            expected[sent % DEPTH] = item;
            sent = sent + 1;
        end else if (full !== 1'b1) $fatal(1, "FIFO_UNKNOWN full");
    end
    always @(posedge read_clk) if (reset_n && get) begin
        if (empty === 1'b0) begin
            if (received >= sent) $fatal(1, "FIFO_UNDERFLOW");
            next_word = expected[received % DEPTH];
            #0.001; // observe the accepted read after nonblocking assignments
            if (head !== next_word)
                $fatal(1, "FIFO_ORDER item=%0d expected=%h got=%h", received, next_word, head);
            received = received + 1;
        end else if (empty !== 1'b1) $fatal(1, "FIFO_UNKNOWN empty");
    end

    task flush;
        begin
            @(negedge write_clk);
            reset_n = 0;
            sent = 0;
            received = 0;
            repeat (3) @(negedge read_clk);
            repeat (3) @(negedge write_clk);
            reset_n = 1;
            repeat (4) @(negedge read_clk);
            if (full !== 0 || empty !== 1) $fatal(1, "FIFO_RESET");
        end
    endtask

    integer i;
    initial begin
        if (DEPTH < 2 || WIDTH < 1 || WRITE_HALF < 1 || READ_HALF < 1)
            $fatal(1, "Supply the declared depth, word size and positive clock intervals");
        put = 0; get = 0; item = 0; reset_n = 1;
        flush();
        // Flush again while a word is outstanding.
        @(negedge write_clk); put = 1; item = '1;
        @(negedge write_clk); put = 0;
        if (sent != 1) $fatal(1, "FIFO_RESET no first write");
        flush();
        @(negedge read_clk); get = 1;
        repeat (3) @(negedge read_clk);
        get = 0;
        // Fill without reads, then hold an additional offer against full.
        @(negedge write_clk); put = 1;
        for (i = 0; i < DEPTH; i = i+1) begin
            item = i * 13 + 5;
            @(negedge write_clk);
        end
        if (sent != DEPTH) $fatal(1, "FIFO_CAPACITY accepted=%0d depth=%0d", sent, DEPTH);
        item = 0;
        repeat (3) @(negedge write_clk);
        // Concurrent writer and reader. Advance the payload only on acceptance.
        fork
            begin
                while (sent < 6*DEPTH) begin
                    @(negedge write_clk);
                    item = (sent - DEPTH) * 29;
                end
                put = 0;
            end
            begin
                @(negedge read_clk); get = 1;
                while (received < 6*DEPTH) @(negedge read_clk);
                repeat (3) @(negedge read_clk);
                get = 0;
            end
        join
        if (received != sent || empty !== 1) $fatal(1, "FIFO_DRAIN");
        $display("FIFO_PASS sent=%0d received=%0d", sent, received);
        $finish;
    end
    // A bounded exercise that cannot drain is incomplete, not a latency limit.
    initial begin
        #((DEPTH+8)*100*(WRITE_HALF+READ_HALF));
        $fatal(1, "FIFO_INCOMPLETE sent=%0d received=%0d", sent, received);
    end
endmodule
