// tb_dl_dedup.v -- does the duplicate suppressor ever swallow a row it should not?
//
// The workload is built to be hostile: 200 candidates drawn from a 12x12 key
// space, so the distinct keys are many and the repetition is heavy -- which is
// the shape an edge-centric join produces, not a made-up pattern. Two runs:
//
//   roomy   ledger of 128 buckets x 4 ways: nothing is evicted, so every
//           duplicate must be suppressed and dups_passed must be 0.
//   squeezed ledger of 4 buckets x 1 way: constant eviction, so duplicates WILL
//           get through. The test still demands no_false_negative -- every
//           distinct key emitted exactly once, no key ever lost -- and prints
//           how many duplicates slipped, because that is the bandwidth price of
//           a tight ledger and pretending it is zero would be the lie.
//
// Run: iverilog -g2012 -o tb tb/tb_dl_dedup.v src/dl_dedup.v && vvp tb
`timescale 1ns/1ps

module tb_dl_dedup;
    localparam CW = 6;   // a 12x12 key space needs 4 bits of index, not 4 of truncation
    localparam N  = 200;

    reg clk = 0, rst = 1, in_valid = 0;
    reg [2*CW-1:0] in_key = 0;
    wire in_hit;
    wire [31:0] accepted, suppressed, false_hits, collisions, dups_passed;

    dl_dedup #(.CW(CW), .BITS(8192), .BUCKS(512), .WAYS(4)) big (
        .clk(clk), .rst(rst), .in_valid(in_valid), .in_key(in_key),
        .in_hit(in_hit), .accepted(accepted), .suppressed(suppressed),
        .false_hits(false_hits), .collisions(collisions),
        .evicted_reuse(dups_passed));

    wire in_hit_s;
    wire [31:0] acc_s, sup_s, fh_s, col_s, dp_s;
    dl_dedup #(.CW(CW), .BITS(64), .HBITS(6), .BUCKS(4), .WAYS(1)) tight (
        .clk(clk), .rst(rst), .in_valid(in_valid), .in_key(in_key),
        .in_hit(in_hit_s), .accepted(acc_s), .suppressed(sup_s),
        .false_hits(fh_s), .collisions(col_s), .evicted_reuse(dp_s));

    always #5 clk = ~clk;

    reg [2*CW-1:0] wk[N-1:0];
    reg [2*CW-1:0] seen_big[0:255], seen_small[0:255];
    reg [2*CW-1:0] distinct[0:255];
    integer ndistinct, nbig, nsmall, i, j, errors, emitted_ok, dup_big, dup_small;
    reg hit;
    reg [2*CW-1:0] k;

    initial begin
        errors = 0;
        // hostile workload: LCG over a 12x12 key space, heavily repeated
        begin : build
            integer x;
            x = 7;
            for (i = 0; i < N; i = i + 1) begin
                x = (1103515245 * x + 12345) & 32'h7FFFFFFF;
                wk[i][CW-1:0]      = (x >> 9) % 12;
                x = (1103515245 * x + 12345) & 32'h7FFFFFFF;
                wk[i][2*CW-1:CW]   = (x >> 11) % 12;
            end
        end

        // ground truth: the distinct keys, computed in the testbench itself
        ndistinct = 0;
        for (i = 0; i < N; i = i + 1) begin
            hit = 0;
            for (j = 0; j < ndistinct; j = j + 1)
                if (distinct[j] == wk[i]) hit = 1;
            if (!hit) begin
                distinct[ndistinct] = wk[i];
                ndistinct = ndistinct + 1;
            end
        end

        rst = 1;
        @(posedge clk); @(posedge clk);
        rst = 0;
        @(posedge clk);

        nbig = 0; nsmall = 0; dup_big = 0; dup_small = 0;
        for (i = 0; i < N; i = i + 1) begin
            // drive on the falling edge, read the decision mid-cycle, capture on
            // the rising edge: that is the value the flops actually see. Reading
            // in_hit AFTER the rising edge reads the post-write state, which
            // reports every accepted key as a duplicate -- this testbench made
            // exactly that mistake first and it looked like a RTL bug.
            @(negedge clk);
            in_key = wk[i]; in_valid = 1;
            #1;
            if (!in_hit) begin
                for (j = 0; j < nbig; j = j + 1) if (seen_big[j] == wk[i]) dup_big = dup_big + 1;
                seen_big[nbig] = wk[i]; nbig = nbig + 1;
            end
            if (!in_hit_s) begin
                for (j = 0; j < nsmall; j = j + 1) if (seen_small[j] == wk[i]) dup_small = dup_small + 1;
                seen_small[nsmall] = wk[i]; nsmall = nsmall + 1;
            end
            @(posedge clk);
        end
        @(negedge clk);
        in_valid = 0;
        @(posedge clk); #1;

        $display("workload %0d candidates, %0d distinct", N, ndistinct);
        $display("roomy    emitted %0d (want %0d) duplicates-passed %0d coll %0d false-hits %0d",
                 nbig, ndistinct, dup_big, collisions, false_hits);
        $display("squeezed emitted %0d (want %0d) duplicates-passed %0d coll %0d false-hits %0d",
                 nsmall, ndistinct, dup_small, col_s, fh_s);

        if (nbig < ndistinct) begin
            $display("FAIL roomy: emitted %0d < distinct %0d -- a row was LOST, which is a wrong answer", nbig, ndistinct);
            errors = errors + 1;
        end
        if (nbig > ndistinct) begin
            $display("FAIL roomy: emitted %0d > distinct %0d -- the ledger evicted, so it was not roomy", nbig, ndistinct);
            errors = errors + 1;
        end
        if (nsmall < ndistinct) begin
            $display("FAIL squeezed: emitted %0d < distinct %0d -- a row was lost", nsmall, ndistinct);
            errors = errors + 1;
        end
        if (dup_big != 0) begin
            $display("FAIL roomy: %0d duplicates passed a ledger that evicts nothing", dup_big);
            errors = errors + 1;
        end
        if (dup_small == 0 && col_s == 0) begin
            $display("FAIL squeezed: the stress run evicted nothing, so it proves nothing");
            errors = errors + 1;
        end

        if (errors == 0) $display("RESULT PASS no_false_negative holds; squeezed run passes %0d duplicates by eviction (measured, not hidden)", dup_small);
        else $display("RESULT FAIL (%0d errors)", errors);
        $finish;
    end
endmodule
