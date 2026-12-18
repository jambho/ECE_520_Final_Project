`timescale 1ns / 1ps
`default_nettype none

module tb_hft_core;

    // ---------------- DUT signals ----------------
    reg         clk = 1'b0;
    reg         rstn;
    reg         start;
    reg         clear_state;
    wire        busy, done;

    reg  [31:0] ts_us, bid_px, ask_px;
    reg  [15:0] bid_sz, ask_sz;
    reg  [7:0]  thresh;
    reg  [31:0] max_spread, order_qty, max_order_sz, max_pos, rate_max, rate_win_us;
    reg         enable;

    wire [1:0]  action;
    wire [3:0]  reject;
    wire [31:0] price, qty;
    wire signed [31:0] position;
    wire [31:0] cycles;


    // ---------------- Instantiation ----------------

    hft_core dut (
        .clk(clk),
        .rstn(rstn),
        .start(start),
        .clear_state(clear_state),
        .busy(busy),
        .done(done),
        .ts_us(ts_us),
        .bid_px(bid_px),
        .ask_px(ask_px),
        .bid_sz(bid_sz),
        .ask_sz(ask_sz),
        .thresh(thresh),
        .max_spread(max_spread),
        .order_qty(order_qty),
        .max_order_sz(max_order_sz),
        .max_pos(max_pos),
        .rate_max(rate_max),
        .rate_win_us(rate_win_us),
        .enable(enable),
        .action(action),
        .reject(reject),
        .price(price),
        .qty(qty),
        .position(position),
        .cycles(cycles)
    );

    // 100 MHz clock
    always #5 clk = ~clk;

    // ---------------- vector reading ----------------
    reg [1023:0] fname;
    integer      fd, nread;
    integer      errors, line, timeout;
    integer      have_first;
    reg  [31:0]  first_cycles;

    // file fields (config)
    reg [31:0] c_thresh, c_spread, c_qty, c_maxord, c_maxpos, c_ratemax, c_ratewin, c_en;
    // file fields (quote + expected)
    reg [31:0] q_ts, q_bpx, q_bsz, q_apx, q_asz;
    reg [31:0] e_act, e_rej, e_px, e_qty;
    integer    e_pos;

    initial begin
        // defaults
        rstn = 1'b0; 
        start = 1'b0;
        clear_state = 1'b0;
        ts_us = 0;
        bid_px = 0;
        ask_px = 0;
        bid_sz = 0;
        ask_sz = 0;
        thresh = 0;
        max_spread = 0;
        order_qty = 0;
        max_order_sz = 0;
        max_pos = 0;
        rate_max = 0;
        rate_win_us = 0;
        enable = 0;
        errors = 0;
        line = 0;
        have_first = 0; 
        first_cycles = 0;

        if (!$value$plusargs("VEC=%s", fname))
           fname = "vectors_s01_balanced.txt";
           //fname = "vectors_s02_buy_signal.txt";
           // fname = "vectors_s03_sell_signal.txt";
           // fname = "vectors_s04_threshold_edges.txt";
           // fname = "vectors_s05_wide_spread.txt";
           // fname = "vectors_s06_invalid_quotes.txt";
           // fname = "vectors_s07_risk_size.txt";
           // fname = "vectors_s08_risk_position.txt";
           // fname = "vectors_s09_risk_rate.txt";
           // fname = "vectors_s10_kill_switch.txt";
           // fname = "vectors_s11_ts_wrap.txt";
           // fname = "vectors_s12_random_fuzz.txt";
           // fname = "vectors_s13_latency_run.txt";


// checker I made to valiate path to folder was correct - folder path is correct and this can be deleted
//---------------------------------------------------------------------------------------------------------
        fd = $fopen(fname, "r");
        if (fd == 0) begin
            $display("ERROR: cannot open vector file '%0s' (use an absolute path)", fname);
            $finish;
        end
//---------------------------------------------------------------------------------------------------------





//---------------------------------------------------------------------------------------------------------
        // reset
        repeat (5) @(posedge clk);
        #1 rstn = 1'b1;
        repeat (2) @(posedge clk);
//---------------------------------------------------------------------------------------------------------





//---------------------------------------------------------------------------------------------------------
        // line 1: configuration
        nread = $fscanf(fd, "%d %d %d %d %d %d %d %d\n",
                        c_thresh, c_spread, c_qty, c_maxord,
                        c_maxpos, c_ratemax, c_ratewin, c_en);
        if (nread != 8) begin
            $display("ERROR: config line needs 8 integers, read %0d", nread);
            $finish;
        end
//---------------------------------------------------------------------------------------------------------

//---------Setting file fields------------------------------------------------------------------------------
        thresh       = c_thresh[7:0];
        max_spread   = c_spread;
        order_qty    = c_qty;
        max_order_sz = c_maxord;
        max_pos      = c_maxpos;
        rate_max     = c_ratemax;
        rate_win_us  = c_ratewin;
        enable       = c_en[0];
        

//---------------------------------------------------------------------------------------------------------
        // clear_state pulse (position / window state to 0)
        @(posedge clk); #1 clear_state = 1'b1;
        @(posedge clk); #1 clear_state = 1'b0;
        @(posedge clk);
//---------------------------------------------------------------------------------------------------------

        // quote loop
        while (!$feof(fd)) begin
            nread = $fscanf(fd, "%d %d %d %d %d %d %d %d %d %d\n",
                            q_ts, q_bpx, q_bsz, q_apx, q_asz,
                            e_act, e_rej, e_px, e_qty, e_pos);
            if (nread == 10) begin
                line = line + 1;

                // drive quote inputs
                ts_us  = q_ts;
                bid_px = q_bpx;
                bid_sz = q_bsz[15:0];
                ask_px = q_apx;
                ask_sz = q_asz[15:0];

                // start: exactly one clock
                @(posedge clk); #1 start = 1'b1;
                @(posedge clk); #1 start = 1'b0;

                // one more clock: `done` may still be high from the previous quote
                @(posedge clk);

                // wait for done (with timeout)
                timeout = 0;
                while (done !== 1'b1 && timeout < 100) begin
                    @(posedge clk);
                    timeout = timeout + 1;
                end
                @(posedge clk); #1;

                if (timeout >= 100) begin
                    $display("FAIL line %0d: timeout waiting for done", line);
                    errors = errors + 1;
                end

                // compare (!== so X/Z count as mismatches)
                if ({30'b0, action} !== e_act || {28'b0, reject} !== e_rej ||
                    price !== e_px || qty !== e_qty || position !== e_pos) begin
                    errors = errors + 1;
                    $display("MISMATCH line %0d: ts=%0d bpx=%0d bsz=%0d apx=%0d asz=%0d",
                             line, q_ts, q_bpx, q_bsz, q_apx, q_asz);
                    $display("   expected act=%0d rej=%0d px=%0d qty=%0d pos=%0d",
                             e_act, e_rej, e_px, e_qty, e_pos);
                    $display("   actual   act=%0d rej=%0d px=%0d qty=%0d pos=%0d",
                             action, reject, price, qty, position);
                end

                // constant cycle count
                if (!have_first) begin
                    first_cycles = cycles;
                    have_first   = 1;
                end else if (cycles !== first_cycles) begin
                    errors = errors + 1;
                    $display("MISMATCH line %0d: cycles=%0d, first quote had %0d",
                             line, cycles, first_cycles);
                end
            end
        end

        $fclose(fd);
        if (errors == 0)
            $display("PASS (%0d quotes, %0d cycles/decision) -- %0s", line, first_cycles, fname);
        else
            $display("FAIL: %0d errors in %0d quotes -- %0s", errors, line, fname);
        $finish;
    end

endmodule
`default_nettype wire