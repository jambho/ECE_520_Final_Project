`default_nettype none
//------------------------------------------------------------------------------

module hft_core (
    input  wire               clk,
    input  wire               rstn,          // synchronous, active low

    input  wire               start,         
    input  wire               clear_state,  
    output reg                busy,
    output reg                done,

    // quote
    input  wire        [31:0] ts_us,
    input  wire        [31:0] bid_px,
    input  wire        [31:0] ask_px,
    input  wire        [15:0] bid_sz,
    input  wire        [15:0] ask_sz,

    // configuration
    input  wire         [7:0] thresh,
    input  wire        [31:0] max_spread,
    input  wire        [31:0] order_qty,
    input  wire        [31:0] max_order_sz,
    input  wire        [31:0] max_pos,
    input  wire        [31:0] rate_max,
    input  wire        [31:0] rate_win_us,
    input  wire               enable,

    // decision
    output reg          [1:0] action,        // 0 NONE, 1 BUY, 2 SELL
    output reg          [3:0] reject,        // b0 SIZE, b1 POS, b2 RATE, b3 KILL
    output reg         [31:0] price,
    output reg         [31:0] qty,
    output reg signed  [31:0] position,      // also the state register
    output reg         [31:0] cycles
);
// Different working states in the FSM

    localparam [2:0] S_IDLE   = 3'd0,
                     S_CALC   = 3'd1,
                     S_DECIDE = 3'd2,
                     S_RISK   = 3'd3,
                     S_COMMIT = 3'd4;
// Different decision states in the FSM

    localparam [1:0] A_NONE = 2'd0,
                     A_BUY  = 2'd1,
                     A_SELL = 2'd2;

    reg [2:0] state;

    // ---- latched quote ------------------------------------------------------
    reg [31:0] l_ts, l_bpx, l_apx;
    reg [15:0] l_bsz, l_asz;

    // ---- rate-window state (position is the output reg above) --------------
    reg [31:0] win_start;
    reg [31:0] win_count;

    reg [31:0] cyc_cnt;

    // ---- CALC stage --------------------------------------------------------
    // imb: 18-bit signed (+-65535).  tot: 17-bit unsigned (0..131070).
    wire signed [17:0] imb  = $signed({2'b00, l_bsz}) - $signed({2'b00, l_asz});
    wire        [16:0] tot  = {1'b0, l_bsz} + {1'b0, l_asz};
    wire        [24:0] prod = thresh * tot;               // 8x17 -> 25 bit (DSP48)

    reg signed [26:0] lhs;        // imb*256, 27-bit signed
    reg signed [26:0] rhs;        // thresh*tot, zero-extended to 27-bit signed
    reg               spread_ok;
    reg               win_expired;

    // ---- DECIDE stage ------------------------------------------------------
    wire signed [26:0] neg_lhs = -lhs;
    wire               buy_w   = spread_ok && (lhs     > rhs);   // both signed 27b
    wire               sell_w  = spread_ok && (neg_lhs > rhs);

    reg         [1:0]  act_r;
    reg         [31:0] px_r;
    reg         [31:0] qty_r;
    reg signed  [32:0] new_pos;   // 33-bit signed: position +- qty cannot overflow

    // ---- RISK stage --------------------------------------------------------
    // |new_pos| as a 33-bit UNSIGNED magnitude (2^32 still fits).
    wire        [32:0] abs_pos = new_pos[32] ? (~new_pos + 33'd1) : new_pos;

    reg         [3:0]  rej_r;

    always @(posedge clk) begin
        if (!rstn) begin
            state       <= S_IDLE;
            busy        <= 1'b0;
            done        <= 1'b0;
            action      <= A_NONE;
            reject      <= 4'd0;
            price       <= 32'd0;
            qty         <= 32'd0;
            position    <= 32'sd0;
            cycles      <= 32'd0;
            win_start   <= 32'd0;
            win_count   <= 32'd0;
            cyc_cnt     <= 32'd0;
            l_ts        <= 32'd0;
            l_bpx       <= 32'd0;
            l_apx       <= 32'd0;
            l_bsz       <= 16'd0;
            l_asz       <= 16'd0;
            lhs         <= 27'sd0;
            rhs         <= 27'sd0;
            spread_ok   <= 1'b0;
            win_expired <= 1'b0;
            act_r       <= A_NONE;
            px_r        <= 32'd0;
            qty_r       <= 32'd0;
            new_pos     <= 33'sd0;
            rej_r       <= 4'd0;
        end else begin
            // clear_state: only when not busy; config is untouched
            if (clear_state && !busy) begin
                position  <= 32'sd0;
                win_start <= 32'd0;
                win_count <= 32'd0;
            end

            if (busy)
                cyc_cnt <= cyc_cnt + 32'd1;




// The Case Statement is used to move the FSM between states, and to set the inputs 

//--------------------------------------------------------------------------------

            case (state)
                //--------------------------------------------------------------
                S_IDLE: begin
                    if (start) begin
                        l_ts    <= ts_us;
                        l_bpx   <= bid_px;
                        l_apx   <= ask_px;
                        l_bsz   <= bid_sz;
                        l_asz   <= ask_sz;
                        done    <= 1'b0;
                        busy    <= 1'b1;
                        cyc_cnt <= 32'd1;
                        state   <= S_CALC;
                    end
                end
                //--------------------------------------------------------------
                S_CALC: begin
                    lhs         <= {imb[17], imb, 8'b0000_0000};   // explicit sign-ext: 1+18+8 = 27 bits
                    rhs         <= $signed({2'b00, prod});          // 27-bit, always >= 0
                    spread_ok   <= (l_apx > l_bpx)
                                   && ((l_bsz != 16'd0) || (l_asz != 16'd0))
                                   && ((l_apx - l_bpx) <= max_spread);
                    win_expired <= ((l_ts - win_start) >= rate_win_us);   // 32b unsigned, wraps
                    state       <= S_DECIDE;
                end
                //--------------------------------------------------------------
                S_DECIDE: begin
                    if (buy_w) begin
                        act_r   <= A_BUY;
                        px_r    <= l_apx;
                        qty_r   <= order_qty;
                        new_pos <= $signed({position[31], position})
                                   + $signed({1'b0, order_qty});
                    end else if (sell_w) begin
                        act_r   <= A_SELL;
                        px_r    <= l_bpx;
                        qty_r   <= order_qty;
                        new_pos <= $signed({position[31], position})
                                   - $signed({1'b0, order_qty});
                    end else begin
                        act_r   <= A_NONE;
                        px_r    <= 32'd0;
                        qty_r   <= 32'd0;
                        new_pos <= $signed({position[31], position});
                    end
                    // window update: EVERY quote, before the rate check
                    if (win_expired) begin
                        win_start <= l_ts;
                        win_count <= 32'd0;
                    end
                    state <= S_RISK;
                end
                //--------------------------------------------------------------
                S_RISK: begin
                    // win_count here is already the post-update value
                    if (act_r != A_NONE)
                        rej_r <= { ~enable,                              // b3 KILL
                                   (win_count >= rate_max),              // b2 RATE
                                   (abs_pos > {1'b0, max_pos}),          // b1 POSITION
                                   (qty_r > max_order_sz) };             // b0 SIZE
                    else
                        rej_r <= 4'd0;
                    state <= S_COMMIT;
                end
                //--------------------------------------------------------------
                S_COMMIT: begin
                    if ((act_r != A_NONE) && (rej_r == 4'd0)) begin
                        position  <= new_pos[31:0];
                        win_count <= win_count + 32'd1;
                    end
                    action <= act_r;
                    reject <= rej_r;
                    price  <= px_r;
                    qty    <= qty_r;
                    cycles <= cyc_cnt + 32'd1;      // include this edge
                    done   <= 1'b1;
                    busy   <= 1'b0;
                    state  <= S_IDLE;
                end
                //--------------------------------------------------------------
                default: begin
                    state <= S_IDLE;
                    busy  <= 1'b0;
                end
            endcase
        end
    end

endmodule
`default_nettype wire