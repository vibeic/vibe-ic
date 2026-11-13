package transport_pkg;
  parameter int W=16;
  typedef struct packed {
    logic valid;
    logic [1:0][W-1:0] key;
  } payload_t;
endpackage
