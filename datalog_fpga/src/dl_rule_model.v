// dl_rule_model.v -- pure Verilog model of one round of the rule
//     path(x,y) :- path(x,z), arc(z,y).
// Every live row is joined against every arc, in one combinational sweep, and
// duplicates are suppressed inside the candidate stream, exactly as the lanes
// suppress them (each lane emits once, the arbiter merges), while a row that is
// already in the relation is NOT suppressed here -- dedup against the relation
// is the driver's job, and pretending otherwise would make the oracle check a
// property the RTL was never asked to hold.
// This is the oracle the lane is checked against; it is deliberately slow.
module dl_rule_model #(
    parameter N    = 8,
    parameter CW   = 4,
    parameter AW   = 7,
    parameter ROWS = 64,
    parameter MAXA = 64
) (
    input  wire [ROWS-1:0]     row_valid,
    input  wire [ROWS*CW-1:0]  dx,
    input  wire [ROWS*CW-1:0]  dy,
    input  wire [(N+1)*AW-1:0] off,
    input  wire [(MAXA*CW)-1:0] dst,   // 64 words x CW
    output reg  [(ROWS*MAXA*2*CW)-1:0] cand_row,
    output reg  [15:0]         cand_count
);
    integer i, a, n, j, k;
    reg [CW-1:0] rx, ry, r2, d;
    reg dup;

    always @(*) begin
        n = 0;
        for (i = 0; i < ROWS; i = i + 1) begin
            if (row_valid[i]) begin
                rx = dx[i*CW +: CW];
                ry = dy[i*CW +: CW];
                for (a = off[ry*AW +: AW]; a < off[(ry+1)*AW +: AW]; a = a + 1) begin
                    d = dst[a*CW +: CW];
                    dup = 0;
                    for (j = 0; j < n; j = j + 1)
                        if ((cand_row[j*2*CW +: CW] == rx) &&
                            (cand_row[j*2*CW + CW +: CW] == d)) dup = 1;
                    // no suppression of rows already live: the accelerator's
                    // contract is the candidate stream, and the relation-level
                    // dedup belongs to the driver that owns the relation.
                    if (!dup) begin
                        cand_row[n*2*CW +: 2*CW] = {rx, d};
                        n = n + 1;
                    end
                end
            end
        end
        cand_count = n;
    end
endmodule
