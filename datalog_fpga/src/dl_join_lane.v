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
    input  wire [1023:0]       dst,         // CSR destinations (<=64 arcs used)
    output reg                 out_valid,
    output reg  [2*CW-1:0]     out_row,
    input  wire                out_ready,
    output reg                 done
);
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

    reg [1:0]       st;
    reg [15:0]      i;          // row cursor
    reg [AW-1:0]    a, aend;    // arc cursor
    reg [CW-1:0]    rx, ry;     // current row

    wire [CW-1:0] dx_i = dx[i*CW +: CW];
    wire [CW-1:0] dy_i = dy[i*CW +: CW];
    wire [AW-1:0] off_y  = off[ry*AW +: AW];
    wire [AW-1:0] off_y1 = off[(ry+1)*AW +: AW];
    wire [CW-1:0] dst_a  = dst[a*CW +: CW];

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
                    st <= SCAN;
                end
            end

            SCAN: begin
                out_valid <= 0;
                if (i >= ROWS) begin
                    st <= FIN;
                end else if (row_valid[i] && owns(i)) begin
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
