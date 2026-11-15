// float_multi: IEEE-754 single-precision floating-point multiplier
// Multi-cycle, counter-driven (counter reg [2:0])
// Stages:
//   counter==0: extract fields
//   counter==1: handle special cases (NaN, inf), normalize mantissas
//   counter==2: multiply mantissas, combine signs, add exponents
//   counter==3: normalize result, round
//   counter==4: assemble output (overflow/underflow handling)
// Lessons applied: IEEE-754 float multiply (canonical pattern),
//                  reset all registered outputs.
module float_multi (
    input  wire        clk,
    input  wire        rst,
    input  wire [31:0] a,
    input  wire [31:0] b,
    output reg  [31:0] z
);

    reg [2:0]  counter;
    reg [23:0] a_mantissa, b_mantissa, z_mantissa;
    reg [9:0]  a_exponent, b_exponent, z_exponent;
    reg        a_sign, b_sign, z_sign;
    reg [49:0] product;
    reg        guard_bit, round_bit, sticky;

    // Combinational temporaries for the round/pack stage
    integer       sh;
    reg  [9:0]    e_r;         // working exponent
    reg  [24:0]   m_r;         // working mantissa (extra bit for carry-out)
    reg           g_r, r_r, s_r;
    reg  [23:0]   full_mant;   // 24-bit significand pre-round
    reg  [26:0]   ext;         // {significand, g, r, s} for subnormal shifting

    always @(posedge clk) begin
        if (rst) begin
            counter     <= 3'd0;
            z           <= 32'd0;
            a_mantissa  <= 24'd0;
            b_mantissa  <= 24'd0;
            z_mantissa  <= 24'd0;
            a_exponent  <= 10'd0;
            b_exponent  <= 10'd0;
            z_exponent  <= 10'd0;
            a_sign      <= 1'b0;
            b_sign      <= 1'b0;
            z_sign      <= 1'b0;
            product     <= 50'd0;
            guard_bit   <= 1'b0;
            round_bit   <= 1'b0;
            sticky      <= 1'b0;
        end else begin
            case (counter)
                3'd0: begin
                    // Extract fields from inputs
                    a_sign     <= a[31];
                    b_sign     <= b[31];
                    a_exponent <= {2'd0, a[30:23]};
                    b_exponent <= {2'd0, b[30:23]};
                    // Mantissa with implicit leading 1 (unless exponent==0)
                    a_mantissa <= a[30:23] == 8'd0 ? {1'b0, a[22:0]} : {1'b1, a[22:0]};
                    b_mantissa <= b[30:23] == 8'd0 ? {1'b0, b[22:0]} : {1'b1, b[22:0]};
                    counter <= 3'd1;
                end

                3'd1: begin
                    // Special cases: NaN, Inf, Zero. (a_mantissa[22:0] is the fraction;
                    // bit [23] is the implicit leading bit already inserted in state 0.)
                    z_sign <= a_sign ^ b_sign;
                    if ((a_exponent[7:0] == 8'hFF && a_mantissa[22:0] != 23'd0) ||
                        (b_exponent[7:0] == 8'hFF && b_mantissa[22:0] != 23'd0)) begin
                        // NaN input -> NaN
                        z <= 32'h7FC00000;
                        counter <= 3'd0;
                    end else if (a_exponent[7:0] == 8'hFF || b_exponent[7:0] == 8'hFF) begin
                        // At least one operand is infinity.
                        if ((a_exponent[7:0] == 8'hFF &&
                             b_exponent[7:0] == 8'd0 && b_mantissa[22:0] == 23'd0) ||
                            (b_exponent[7:0] == 8'hFF &&
                             a_exponent[7:0] == 8'd0 && a_mantissa[22:0] == 23'd0)) begin
                            // Inf * 0 = NaN
                            z <= 32'h7FC00000;
                        end else begin
                            // Inf result with correct sign
                            z <= {a_sign ^ b_sign, 8'hFF, 23'd0};
                        end
                        counter <= 3'd0;
                    end else if ((a_exponent[7:0] == 8'd0 && a_mantissa[22:0] == 23'd0) ||
                                 (b_exponent[7:0] == 8'd0 && b_mantissa[22:0] == 23'd0)) begin
                        // A true zero operand -> signed zero.
                        z <= {a_sign ^ b_sign, 31'd0};
                        counter <= 3'd0;
                    end else begin
                        // Prepare denormal operands for normalization.
                        // For exp==0 (subnormal), the true exponent is 1 (not 0) and
                        // there is no implicit leading 1; state 0 already left bit[23]=0.
                        if (a_exponent[7:0] == 8'd0) a_exponent <= 10'd1;
                        if (b_exponent[7:0] == 8'd0) b_exponent <= 10'd1;
                        counter <= 3'd5;
                    end
                end

                // Normalize denormal operand A (shift left until bit[23]=1).
                3'd5: begin
                    if (a_mantissa[23] == 1'b0) begin
                        a_mantissa <= a_mantissa << 1;
                        a_exponent <= a_exponent - 10'd1;
                    end else begin
                        counter <= 3'd6;
                    end
                end

                // Normalize denormal operand B.
                3'd6: begin
                    if (b_mantissa[23] == 1'b0) begin
                        b_mantissa <= b_mantissa << 1;
                        b_exponent <= b_exponent - 10'd1;
                    end else begin
                        counter <= 3'd2;
                    end
                end

                3'd2: begin
                    // Multiply mantissas, combine exponents
                    product    <= a_mantissa * b_mantissa;
                    z_exponent <= a_exponent + b_exponent - 10'd127;
                    counter    <= 3'd3;
                end

                3'd3: begin
                    // Normalize. Product of two 24-bit significands (each 1.xxx in
                    // [2^23,2^24)) lies in [2^46, 2^48). Value = product/2^46 in [1,4).
                    if (product[47]) begin
                        // value in [2,4): leading 1 at bit 47 -> shift, exp+1
                        z_mantissa <= product[47:24];
                        guard_bit  <= product[23];
                        round_bit  <= product[22];
                        sticky     <= |product[21:0];
                        z_exponent <= z_exponent + 10'd1;
                    end else begin
                        // value in [1,2): leading 1 at bit 46
                        z_mantissa <= product[46:23];
                        guard_bit  <= product[22];
                        round_bit  <= product[21];
                        sticky     <= |product[20:0];
                    end
                    counter <= 3'd4;
                end

                3'd4: begin
                    // Round + pack (all blocking so z reflects rounded value).
                    e_r       = z_exponent;
                    full_mant = z_mantissa;   // 24-bit significand, leading 1 at [23]
                    g_r       = guard_bit;
                    r_r       = round_bit;
                    s_r       = sticky;

                    // Interpret e_r as signed (bias-127). If <= 0 the result is
                    // subnormal or zero: shift the significand right to align to a
                    // minimum exponent of 1, folding shifted-out bits into g/r/s.
                    if ($signed(e_r) <= 0) begin
                        // amount to shift so exponent becomes 1
                        sh = 1 - $signed(e_r);
                        // Extended field: {24-bit significand, guard, round, sticky}.
                        // Collapse existing g/r/s into a single trailing sticky first
                        // (they represent value below the significand LSB).
                        ext = {full_mant, 1'b0, 1'b0, (g_r | r_r | s_r)};
                        if (sh >= 27) begin
                            s_r       = |ext;
                            g_r       = 1'b0;
                            r_r       = 1'b0;
                            full_mant = 24'd0;
                        end else begin
                            // Bits [sh-1:0] of ext are lost -> accumulate into sticky.
                            s_r       = |(ext & ((27'd1 << sh) - 27'd1));
                            ext       = ext >> sh;
                            g_r       = ext[2];
                            r_r       = ext[1];
                            s_r       = s_r | ext[0];
                            full_mant = ext[26:3];
                        end
                        e_r = 10'd1;   // subnormal reference exponent
                    end

                    // Round to nearest even on the 24-bit significand.
                    m_r = {1'b0, full_mant};
                    if (g_r && (r_r || s_r || full_mant[0])) begin
                        m_r = m_r + 25'd1;
                    end

                    // Rounding carry-out (mantissa overflowed to bit 24)
                    if (m_r[24]) begin
                        m_r = m_r >> 1;
                        e_r = e_r + 10'd1;
                    end

                    // Pack, resolving normal / subnormal / zero / overflow.
                    if ($signed(e_r) >= 255) begin
                        // overflow -> infinity
                        z <= {z_sign, 8'hFF, 23'd0};
                    end else if (m_r[23] == 1'b0) begin
                        // still no leading 1 -> subnormal (exponent field 0)
                        if (m_r[23:0] == 24'd0)
                            z <= {z_sign, 8'd0, 23'd0};        // zero
                        else
                            z <= {z_sign, 8'd0, m_r[22:0]};    // subnormal
                    end else begin
                        // normalized result
                        z <= {z_sign, e_r[7:0], m_r[22:0]};
                    end
                    counter <= 3'd0;
                end

                default: counter <= 3'd0;
            endcase
        end
    end

endmodule
