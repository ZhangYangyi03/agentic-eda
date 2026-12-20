// tb_dl_round.v -- one round of the accelerator, checked against a pure model.
//
// The graph is a chain 0->1->...->7 and the delta is the 7 arc rows, so one
// round joins each row (x,x+1) against the one arc leaving x+1 and must produce
// exactly the 6 pairs (x,x+2). Rather than write that out, a pure Verilog model
// of the rule computes it, and the merged lane stream is compared to it as a
// SET -- lanes emit in whatever order their banks finish, so order is not part
// of the contract and the test does not pretend it is.
//
// Three checks, all of which must pass:
//   1. correctness: the merged lane stream, de-duplicated, equals the model's
//      candidate set. A policy that drops a worker's contribution fails here.
//   2. no duplicates: each candidate is emitted once across all lanes, which is
//      what makes the union in the driver's dedup a set union and not a
//      counting problem.
//   3. cost: cycles to finish the round, per policy, counted, not asserted --
//      the number is the reason the policies are swappable at all.
//
// Run: iverilog -g2012 -o tb tb/tb_dl_round.v src/*.v && vvp tb
`timescale 1ns/1ps

module tb_dl_round;
    localparam N    = 16;
    localparam CW   = 4;
    localparam AW   = 7;
    localparam ROWS = 16;
    localparam W    = 4;
    localparam RUN  = 2;

    reg clk = 0, rst = 1, start = 0, out_ready = 1;
    reg [ROWS-1:0]    row_valid;
    reg [ROWS*CW-1:0] dx, dy;
    reg [(N+1)*AW-1:0] off;
    reg [1023:0]      dst;

    wire out_valid, done;
    wire [2*CW-1:0] out_row;

    integer pol, i, got, errors, cycles, round_cycles;
    integer o, a;
    reg [2*CW-1:0] seen[0:255];
    integer nseen;
    reg dup;
    integer expect_count;

    // the model's answer, computed once, deterministic
    wire [(ROWS*64*2*CW)-1:0] m_row;
    wire [15:0] m_count;

    dl_rule_model #(.N(N), .CW(CW), .AW(AW), .ROWS(ROWS), .MAXA(64)) u_model (
        .row_valid(row_valid), .dx(dx), .dy(dy), .off(off), .dst(dst),
        .cand_row(m_row), .cand_count(m_count));

    // one DUT per policy, selected by a mux so the comparison is apples to apples
    wire [3*2*CW-1:0] t_out_row;
    wire [2:0] t_out_valid, t_done;
    genvar p;
    generate
        for (p = 0; p < 3; p = p + 1) begin : dut
            datalog_accel_top #(.N(N), .CW(CW), .AW(AW), .ROWS(ROWS), .W(W),
                                .POL(p), .RUN(RUN)) u_top (
                .clk(clk), .rst(rst), .start(start),
                .row_valid(row_valid), .dx(dx), .dy(dy), .off(off), .dst(dst),
                .out_valid(t_out_valid[p]),
                .out_row(t_out_row[p*2*CW +: 2*CW]),
                .out_ready(out_ready),
                .done(t_done[p]));
        end
    endgenerate

    // the policy under test is wired through by hand, because iverilog will not
    // index a generate array by a variable
    integer drop;                   // +mutant: silence one policy, test must FAIL
    initial drop = $test$plusargs("mutant");
    wire        dv_raw = (pol == 0) ? t_out_valid[0] :
                         (pol == 1) ? t_out_valid[1] : t_out_valid[2];
    wire        dv = dv_raw && !(drop && pol == 1);   // mutant: starve a policy
    wire [2*CW-1:0] dr = (pol == 0) ? t_out_row[0*2*CW +: 2*CW] :
                         (pol == 1) ? t_out_row[1*2*CW +: 2*CW] :
                                      t_out_row[2*2*CW +: 2*CW];
    wire        dd = (pol == 0) ? t_done[0] :
                     (pol == 1) ? t_done[1] : t_done[2];

    always #5 clk = ~clk;

    task build_chain;
        begin
            off = 0; dst = 0;
            // node k has one outgoing arc while k < N-1, so off[k] = min(k, N-1)
            for (i = 0; i <= N; i = i + 1)
                off[i*AW +: AW] = (i < N - 1) ? i : (N - 1);
            for (i = 0; i < N - 1; i = i + 1) dst[i*CW +: CW] = i + 1;
            // one outgoing arc per node, except the last
            for (i = 0; i < ROWS; i = i + 1) begin
                row_valid[i] = (i < N - 1);
                dx[i*CW +: CW] = i;
                dy[i*CW +: CW] = (i < N - 1) ? i + 1 : 0;
            end
        end
    endtask

    task sort_seen;
        integer a1, b1;
        reg [2*CW-1:0] t;
        begin
            for (a1 = 0; a1 < nseen; a1 = a1 + 1)
                for (b1 = a1 + 1; b1 < nseen; b1 = b1 + 1)
                    if (seen[b1] < seen[a1]) begin
                        t = seen[a1]; seen[a1] = seen[b1]; seen[b1] = t;
                    end
        end
    endtask

    task check_model_set;
        integer j, found, missing;
        reg [2*CW-1:0] want;
        begin
            sort_seen;
            missing = 0;
            for (j = 0; j < m_count; j = j + 1) begin
                want = m_row[j*2*CW +: 2*CW];
                found = 0;
                for (i = 0; i < nseen; i = i + 1)
                    if (seen[i] == want) found = 1;
                if (!found) begin
                    missing = missing + 1;
                    $display("  MISSING candidate x=%0d y=%0d",
                             want[2*CW-1:CW], want[CW-1:0]);
                end
            end
            if (nseen != m_count) begin
                $display("  COUNT MISMATCH lanes=%0d model=%0d", nseen, m_count);
                errors = errors + 1;
            end
            if (missing) begin
                $display("  %0d candidates never produced", missing);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        errors = 0;
        build_chain;
        if (drop) $display("MUTANT: the round-robin policy's output stream is silenced");
        got = 0;
        #1;                       // let the model settle before reading its count
        $display("tb_dl_round: N=%0d ROWS=%0d W=%0d chain graph", N, ROWS, W);
        $display("model produces %0d candidates for one round", m_count);

        for (pol = 0; pol < 3; pol = pol + 1) begin
            nseen = 0; cycles = 0; dup = 0;
            rst = 1; start = 0;
            @(posedge clk); @(posedge clk);
            rst = 0;
            @(posedge clk);
            start = 1;
            @(posedge clk);
            start = 0;

            while (!dd && cycles < 1000) begin
                @(posedge clk);
                cycles = cycles + 1;
                if (dv) begin
                    for (i = 0; i < nseen; i = i + 1)
                        if (seen[i] == dr) dup = dup + 1;
                    if (nseen < 256) begin
                        seen[nseen] = dr;
                        nseen = nseen + 1;
                    end
                end
            end
            @(posedge clk);

            #1;
            $write("policy %0s cycles %0d candidates %0d dup %0d : ",
                   (pol == 0) ? "up   " : (pol == 1) ? "down " : "chunk",
                   cycles, nseen, dup);
            if (dup != 0) begin
                $display("FAIL (%0d duplicates)", dup);
                errors = errors + 1;
            end else begin
                check_model_set;
                if (errors == 0) $display("PASS"); else $display("FAIL");
            end
        end

        if (drop) begin
            if (errors == 0) $display("MUTANT RESULT PASS -- the test is blind");
            else             $display("MUTANT RESULT FAIL, as required (%0d errors)", errors);
        end
        else if (errors == 0) $display("RESULT PASS");
        else $display("RESULT FAIL (%0d errors)", errors);
        $finish;
    end
endmodule
