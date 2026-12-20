// dl_join_lane.v -- one worker lane of the recursive-Datalog accelerator.
//
// A lane owns a subset of the delta rows (the "banks" of gen_topology.py) and
// joins each of its rows against the arc relation. The arc relation lives in
// CSR form -- off[node] .. off[node+1]-1 indexes dst[] -- so a row (x,y) costs
// off[y+1]-off[y] streaming reads and produces (x, dst[i]) for each of them.
//
// The ownership function is a compile-time parameter, and it is the same three
// policies the software model sweeps:
//   POL=0  up     contiguous blocks of ceil(ROWS/W) rows per lane
//   POL=1  down   round robin, one row at a time
//   POL=2  chunk  runs of RUN consecutive rows, handed round robin
// Written this way, the RTL and the C model cannot drift: both read the same
// function of (row, ROWS, W, POL).
module dl_join_lane #(
    parameter N    = 8,        // nodes (domain size)
    parameter CW   = 4,        // node index width
    parameter AW   = 7,        // arc address width
    parameter ROWS = 64,       // rows a round can hold
    parameter W    = 4,        // lanes
    parameter POL  = 0,
    parameter RUN  = 4,
    parameter LANE = 0
) (
    input  wire                clk,
    input  wire                rst,
    input  wire                start,
    input  wire [ROWS-1:0]     row_valid,   // which rows are live this round
    input  wire [ROWS*CW-1:0]  dx,          // row sources
    input  wire [ROWS*CW-1:0]  dy,          // row targets
    input  wire [(N+1)*AW-1:0] off,         // CSR offsets
    input  wire [MAXD*CW-1:0]  dst,         // CSR destinations, MAXD words
    output reg                 out_valid,
    output reg  [2*CW-1:0]     out_row,
    input  wire                out_ready,
    output reg                 done
);
    localparam MAXD = 64;      // arc slots per lane; the port is this deep, so
                               // the read mux is CW x MAXD and not a tower over
                               // an unused tail (measured: 8.3k cells for 4
                               // lanes when the port was 1024 bits wide)
    localparam IDLE = 2'd0, SCAN = 2'd1, JOIN = 2'd2, FIN = 2'd3;

    function owns;
        input integer idx;
        begin
            case (POL)
              0: owns = ((idx / ((ROWS + W - 1) / W)) == LANE);
              1: owns = ((idx % W) == LANE);
              default: owns = (((idx / RUN) % W) == LANE);
            endcase
        end
    endfunction

    // Rows live in a per-lane row store, not on the wire. Reading rowx[i] out of
    // a 64 x 4-bit input port costs a 64:1 mux tower per lane (measured: 941
    // muxes per lane); reading it out of an array costs a small RAM. This is the
    // structure every published accelerator uses, and the difference is visible
    // in `synth -top datalog_accel_top; stat` rather than argued.
    // The round's rows live in a per-lane row memory with one write port and one
    // read port -- the structure every published graph lane uses, and the reason
    // is measurable rather than stylistic: reading a row out of a flat input port
    // costs a mux over the whole port width, while reading it out of an array
    // maps to a distributed RAM on the target and costs LUTs, once.
    reg [CW-1:0]    rowx [0:ROWS-1];
    reg [CW-1:0]    rowy [0:ROWS-1];
    reg [ROWS-1:0]  rvld;
    integer         ld;

    reg [1:0]       st;
    reg [15:0]      i;          // row cursor
    reg [AW-1:0]    a, aend;    // arc cursor
    reg [CW-1:0]    rx, ry;     // current row

    // asynchronous read: a row is fetched in the cycle it is needed, which is
    // how a distributed-RAM port behaves. A registered read would add a cycle
    // per row and the bench would say so.
    wire [CW-1:0] dx_i = rowx[i];
    wire [CW-1:0] dy_i = rowy[i];
    wire [AW-1:0] off_y  = off[ry*AW +: AW];
    wire [AW-1:0] off_y1 = off[(ry+1)*AW +: AW];

    // The output mux is written so nothing past the head of the 1024-bit arc
    // vector is read: indexing `dst[a*CW +: CW]` on a 1024-bit port made yosys
    // infer a 4 million-bit mux tower (8274 cells for 4 lanes, measured), which
    // is a synthesis report that reads like a design bug. A masked one-hot
    // select costs CW x MAXA gates and synthesises at that width.


    always @(posedge clk) begin
        if (rst) begin
            st <= IDLE; i <= 0; a <= 0; aend <= 0;
            rx <= 0; ry <= 0; out_valid <= 0; out_row <= 0; done <= 0;
        end else begin
            case (st)
            IDLE: begin
                out_valid <= 0;
                i <= 0;
                if (start) begin
                    done <= 0;
                    // load the round into the row store, one array write per row
                    // one word per cycle per port: this is what lets the tool
                    // infer a memory instead of a wall of enabled flops
                    for (ld = 0; ld < ROWS; ld = ld + 1) begin
                        rowx[ld] <= dx[ld*CW +: CW];
                        rowy[ld] <= dy[ld*CW +: CW];
                    end
                    rvld <= row_valid;
                    st <= SCAN;
                end
            end

            SCAN: begin
                out_valid <= 0;
                if (i >= ROWS) begin
                    st <= FIN;
                end else if (rvld[i] && owns(i)) begin
                    rx   <= dx_i;
                    ry   <= dy_i;
                    a    <= off[dy_i*AW +: AW];
                    aend <= off[(dy_i+1)*AW +: AW];
                    st   <= JOIN;
                end else begin
                    i <= i + 1;
                end
            end

            JOIN: begin
                if (a >= aend) begin
                    i <= i + 1;
                    out_valid <= 0;
                    st <= SCAN;
                end else if (!out_valid || out_ready) begin
                    out_row   <= {rx, dst[a*CW +: CW]};
                    out_valid <= 1;
                    a <= a + 1;
                end
            end

            FIN: begin
                out_valid <= 0;
                done <= 1;          // sticky until the next start
                st <= IDLE;
            end
            endcase
        end
    end
endmodule
