// datalog_accel_top.v -- W lanes, one arbiter, one round of the fixpoint.
//
// This file is the accelerator's round, in RTL: every lane joins its share of
// the delta rows against the arc relation, and the arbiter merges the lanes
// into one candidate stream. It does not do the dedup and the fixpoint loop --
// that is the driver's job in the software model -- and the testbench says so
// in its header rather than pretending this block closes the loop.
//
// What the RTL is FOR, given that: it makes the ownership function a fact of
// hardware rather than of a Python list. POL selects one of the three policies
// and the same file synthesises; the testbench runs one pure Verilog model of
// the rule and one lane, and requires identical candidate streams, which is
// the check a generated header alone cannot give you.
module datalog_accel_top #(
    parameter N    = 8,
    parameter CW   = 4,
    parameter AW   = 7,
    parameter ROWS = 64,
    parameter W    = 4,
    parameter POL  = 0,
    parameter RUN  = 4
) (
    input  wire                clk,
    input  wire                rst,
    input  wire                start,
    input  wire [ROWS-1:0]     row_valid,
    input  wire [ROWS*CW-1:0]  dx,
    input  wire [ROWS*CW-1:0]  dy,
    input  wire [(N+1)*AW-1:0] off,
    input  wire [1023:0]       dst,
    output wire                out_valid,
    output wire [2*CW-1:0]     out_row,
    input  wire                out_ready,
    output wire                done
);
    wire [W-1:0] lane_out_valid;
    wire [W*2*CW-1:0] lane_out_row;
    wire [W-1:0] lane_done;

    genvar g;
    generate
        for (g = 0; g < W; g = g + 1) begin : lanes
            dl_join_lane #(.N(N), .CW(CW), .AW(AW), .ROWS(ROWS), .W(W),
                           .POL(POL), .RUN(RUN), .LANE(g)) u_lane (
                .clk(clk), .rst(rst), .start(start),
                .row_valid(row_valid), .dx(dx), .dy(dy),
                .off(off), .dst(dst),
                .out_valid(lane_out_valid[g]),
                .out_row(lane_out_row[g*2*CW +: 2*CW]),
                .out_ready(out_ready),
                .done(lane_done[g]));
        end
    endgenerate

    // round-robin arbiter: lowest busy lane wins, so no lane can starve
    reg [7:0] rr;
    reg        have;
    reg [7:0]  pick;
    integer    k;
    always @(*) begin
        have = 0; pick = 0;
        for (k = 0; k < W; k = k + 1) begin
            if (!have && lane_out_valid[(rr + k) % W]) begin
                have = 1;
                pick = (rr + k) % W;
            end
        end
    end

    assign out_valid = have;
    assign out_row   = lane_out_row[pick*2*CW +: 2*CW];
    assign done      = &lane_done;

    always @(posedge clk) begin
        if (rst) rr <= 0;
        else if (have && out_ready) rr <= (pick + 1) % W;
    end
endmodule
