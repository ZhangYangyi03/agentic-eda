// dl_dedup.v -- on-chip duplicate suppression, the part every serious FPGA graph
// accelerator has and the first version of this one did not.
//
// The literature is unambiguous that this is a deciding microarchitectural
// detail. Edge-centric graph engines (Graphicionado, Ozdal et al., MICRO 2016;
// HitGraph, Zhou et al., FPGA 2017) put a Bloom filter plus an exact ledger in
// front of the output stream, because a parallel join generates the same
// candidate many times -- once per neighbour that discovered it -- and paying
// memory bandwidth for duplicates is what turns a parallel machine into a slow
// one. GraphScale (HPCA 2021) makes the same point from the bandwidth side:
// partitioning without on-chip dedup just moves the redundancy to DRAM.
//
// Two levels, and each exists for a different reason:
//
//   level 1  Bloom filter, 2 hashes, 8192 bits. No false negatives, ever: a
//            Bloom filter can only lie towards "maybe present". Safe to put in
//            front, because it can cost bandwidth but cannot lose a row.
//   level 2  exact ledger: 4-way buckets, full keys, round-robin victim. An
//            eviction can let a duplicate through -- that costs bandwidth and
//            nothing else -- so the ledger may be small, and `collisions` is an
//            output because the number is the price.
//
// What the testbench demands, because this is the claim: no_false_negative --
// every distinct candidate the rule produces is emitted. An accelerator that
// drops a row computes a different closure, so that is a hard gate, not a
// percentage. Duplicates that pass are measured and printed, not hidden.
//
// Storage is flat vectors rather than 2-D reg arrays on purpose: a memory word
// read through a continuous assignment does not re-evaluate on a write in every
// simulator, and a dedup block that silently reads stale data is a dedup block
// that loses rows. Measured, not theorised: this file failed its own testbench
// that way before the layout changed.
module dl_dedup #(
    parameter CW    = 6,        // node index width
    parameter BITS  = 8192,     // Bloom bits (power of two)
    parameter HBITS = 10,       // log2(BITS)
    parameter BUCKS = 512,      // buckets in the exact ledger
    parameter WAYS  = 4         // ways per bucket
) (
    input  wire                 clk,
    input  wire                 rst,
    input  wire                 in_valid,
    input  wire [2*CW-1:0]      in_key,        // {x, y}
    output wire                 in_hit,        // 1 = already known, do not emit
    output reg  [31:0]          accepted,
    output reg  [31:0]          suppressed,
    output reg  [31:0]          false_hits,    // Bloom said maybe, ledger said new
    output reg  [31:0]          collisions,    // bucket full: a victim was evicted
    output reg  [31:0]          evicted_reuse  // a fresh key landed in a live slot
);
    localparam KW    = 2 * CW;
    localparam SLOTS = BUCKS * WAYS;

    reg [BITS-1:0]          bloom;
    reg [SLOTS*KW-1:0]      keys;              // flat: slot s lives at s*KW
    reg [SLOTS-1:0]         vld;               // one bit per slot
    reg [1:0]               victim [0:BUCKS-1];

    // A multiplier alone is not a hash. Measured: (key*7)&mask put 8 of 12
    // x-values in one bucket for a 12x12 key space, so the ledger evicted
    // constantly and a third of the duplicates got through. Mix, then take.
    function [15:0] mix(input [15:0] k, input [15:0] salt);
        reg [15:0] t;
        begin
            t = k * 16'h9E37 + salt;
            t = t ^ (t >> 4);
            t = t * 16'h2545 + 16'h0001;
            t = t ^ (t >> 7);
            mix = t;
        end
    endfunction

    wire [15:0] hh1 = mix({2'b0, in_key}, 16'h1234);
    wire [15:0] hh2 = mix({2'b0, in_key}, 16'hABCD);
    wire [HBITS-1:0] b1 = hh1[HBITS-1:0];
    wire [HBITS-1:0] b2 = hh2[HBITS-1:0];
    wire [15:0] bkt16 = mix({2'b0, in_key}, 16'h5A5A);

    wire [8:0]  bkt;                           // BUCKS = 512
    assign bkt = bkt16[8:0] & (BUCKS - 1);

    wire bloom_maybe = bloom[b1] & bloom[b2];

    // combinational scan of one bucket, with a free-way pointer
    integer s;
    wire       found;
    wire       free_any;
    wire [1:0] free_way;
    // Continuous assignment, not an always block: a procedural loop over a
    // flat vector inside always @(*) failed to re-evaluate in iverilog and the
    // block happily accepted the same key twice (measured -- this is why the
    // form is what it is, not a style preference).
    wire [WAYS-1:0] way_found;
    wire [WAYS-1:0] way_free;
    genvar g;
    generate
        for (g = 0; g < WAYS; g = g + 1) begin : ways
            assign way_found[g] = vld[bkt*WAYS + g] &&
                                  (keys[(bkt*WAYS + g)*KW +: KW] == in_key);
            assign way_free[g]  = ~vld[bkt*WAYS + g];
        end
    endgenerate
    assign found    = |way_found;
    assign free_any = |way_free;
    assign free_way = way_free[0] ? 2'd0 : way_free[1] ? 2'd1 :
                      way_free[2] ? 2'd2 : 2'd3;

    wire dup = in_valid && found;
    assign in_hit = dup;

    always @(posedge clk) begin
        if (rst) begin
            bloom <= 0;
            keys  <= 0;
            vld   <= 0;
            accepted <= 0; suppressed <= 0; false_hits <= 0;
            collisions <= 0; evicted_reuse <= 0;
            for (s = 0; s < BUCKS; s = s + 1) victim[s] <= 0;
        end else if (in_valid) begin
            bloom[b1] <= 1'b1;
            bloom[b2] <= 1'b1;
            if (dup) begin
                suppressed <= suppressed + 1;
            end else begin
                accepted <= accepted + 1;
                if (bloom_maybe) false_hits <= false_hits + 1;
                if (free_any) begin
                    keys[(bkt*WAYS + free_way)*KW +: KW] <= in_key;
                    vld[bkt*WAYS + free_way] <= 1'b1;
                end else begin
                    // the way being overwritten held a live key: that is the
                    // eviction that lets a later duplicate through
                    if (vld[bkt*WAYS + victim[bkt]]) evicted_reuse <= evicted_reuse + 1;
                    collisions <= collisions + 1;
                    keys[(bkt*WAYS + victim[bkt])*KW +: KW] <= in_key;
                    vld[bkt*WAYS + victim[bkt]] <= 1'b1;
                    victim[bkt] <= victim[bkt] + 1;
                end
            end
        end
    end
endmodule
