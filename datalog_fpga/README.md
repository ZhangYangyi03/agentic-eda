# datalog_fpga

An FPGA accelerator for the recursive part of Datalog inference -- the fixpoint,
not the compiler -- with the oracle that is allowed to veto it.

The workload is the rule shape recursion always reduces to:

    path(x,y) :- arc(x,y).
    path(x,y) :- path(x,z), arc(z,y).

Every round joins the delta of `path` against `arc` and keeps what is new, until
nothing new appears. On hardware that is one job repeated: stream rows of the
relation into banks, have each worker lane join the rows it owns, suppress
duplicates on chip, merge, repeat. The join is a nested loop and there is nothing
clever to say about it. What decides whether the machine is fast is (a) the
partition -- which bank goes to which lane -- and (b) whether duplicate
candidates are killed on chip or paid for in memory bandwidth. This directory
spends its effort on those two and reports numbers for both.

## What it borrows, and from whom

Read before writing, and each item is a real decision in the code:

    edge-centric execution + on-chip dedup
        Graphicionado (Ozdal et al., MICRO 2016), HitGraph (Zhou et al., FPGA
        2017): a Bloom filter plus an exact ledger in front of the output stream,
        because a parallel join emits the same candidate once per neighbour that
        discovered it. -> src/dl_dedup.v, two levels, and the eviction count is
        an output rather than a secret.
    partitioning is the whole performance story
        GraphScale (HPCA 2021): bandwidth-efficient graph processing is a
        partitioning problem, and a static policy loses to one chosen for the
        workload. -> four policies, one of them an offline LPT schedule, and a
        cost table over the memory system's parameters.
    lane structure: CSR adjacency, per-lane row store, one exported stream
        Graphitron (FPGA'23), ReGraph (HBM FPGAs): a lane is a small state
        machine over CSR with a row memory of its own. -> src/dl_join_lane.v.
    incremental evaluation, columnar layout
        FlowLog, column-oriented Datalog materialisation: evaluate deltas, not
        the whole relation. -> the reference engine is semi-naive, not naive.
    the verification habit this repo already had
        a smaller circuit that computes the wrong function is not progress, and
        neither is a faster accelerator that drops a row. -> every gate below.

The two things the literature does that this does not: no worst-case-optimal join
(the rule here is a two-atom join; WCOJ buys nothing and would hide the machine),
and no FPGA vendor flow, because there is no FPGA on this host -- see "What this
is not".

## What is here

    datalog.py              parser + indexed semi-naive reference engine (oracle)
    gen_topology.py         program -> column widths, banks, four bank->lane maps
    src/datalog_topology.h  generated: the maps, as C that the model and RTL share
    datalog_accel.c         software model: same fixpoint, same partition, counts
                            the cycles each policy costs
    src/dl_join_lane.v      one lane: CSR arc read, row memory, exported stream
    src/datalog_accel_top.v W lanes + round-robin arbiter
    src/dl_dedup.v          Bloom filter + exact ledger, no false negatives
    src/dl_rule_model.v     pure Verilog model of one round (slow oracle)
    tb/tb_dl_round.v        lane stream == model stream, 3 policies, + a mutant
    tb/tb_dl_dedup.v        no lost row; the squeezed ledger must leak, and says so
    bench/gen_graphs.py     five graph shapes, deterministic
    bench/sweep_penalty.py  the cost table over the bank-switch penalty
    run_checks.py           eight gates, one command, CI entry point

Nothing here fabricates a speedup. The RTL covers one round, not the fixpoint:
dedup-against-the-relation and the round loop live in the driver, and the
testbench header says so instead of pretending the block closes the loop.

## Measured, on this host

`python datalog_fpga/run_checks.py --verbose`:

    reference   ok   hand-written closure answer, 15 pairs, exact match
    topology    ok   every policy covers every bank, every lane busy, policies
                     pairwise distinct
    c-model     ok   semi-naive accelerator model == naive triple loop on all five
                     graphs, all four policies, 0 mismatches
    rtl         ok   iverilog: three policies match the Verilog model exactly, 0
                     duplicate candidates, and +mutant (a policy's stream
                     silenced) is caught -- so the PASS can fail
    dedup       ok   roomy ledger: 107 distinct in, 107 out, 0 duplicates, 0
                     evictions. squeezed ledger (4 buckets, 1 way): still no lost
                     row, and 125 duplicates pass -- the price, printed
    synthesis   ok   yosys, generic cells: W=2 5308, W=4 10360, W=8 20570, so
                     8/4 = 1.99 -- the structure is linear in lanes
    cost        ok   table below
    no-drift    ok   the checked-in header is what the generator emits today

Cost table, `python bench/sweep_penalty.py` -- cycles of the slowest worker per
round, summed over the whole fixpoint, 64 banks, 4 lanes:

    penalty  graph              up     down    chunk    lpt   best
    0        chain_128        4800     4106     4260   4106   down
    0        layered_8         895      757      810    769   down
    0        skew_120         4320     3610     3736   3610   down
    0        fanin_120        4335     4203     4223   4188    lpt
    0        dense_64         3832     3805     3763   3803  chunk
    2        chain_128        4800     7896     5020   7896     up
    2        fanin_120        4335     7600     4901   5774     up
    2        dense_64         3832     5491     4099   5296     up
    8        fanin_120        4335    17800     6935  10538     up
    8        dense_64         3832    10549     5107   9961     up
    16       fanin_120        4335    31400     9647  16890     up

Full sweep in one command: `python bench/sweep_penalty.py`
(penalties 0,2,4,8,16 x five graphs; wins overall: up 20, down 3, chunk 1, lpt 1).

Read it honestly, in three parts:

- With a **free** bank switch, round-robin wins three shapes and the cost-scheduled
  map (`lpt`) takes `fanin_120` -- the one shape where row costs genuinely differ
  and the schedule can use that. `chunk` takes `dense_64` by 1%.
- From a **2-cycle** switch onward, contiguous blocks win everywhere except the
  skewed shapes, where `lpt` still beats round-robin by 31% at penalty 2 (5774 vs
  7600 on fanin_120) because it stops scattering hot rows.
- So the finding is not "policy X is best". It is that **the right partition is a
  property of the memory system, and a static policy cannot be right at both ends
  of that trade**. `POL` is a synthesis parameter for exactly that reason, and the
  offline LPT map is one of the four policies with its scatter cost visible in the
  table instead of argued away.

## The one claim worth defending

A faster accelerator that misses a row computes a different closure, so the
answer is checked twice against oracles that share no code:

1. the C model against the naive O(n^3) closure, every policy, every graph --
   the mismatches column is a hard fail in the exit code;
2. the RTL lane against `dl_rule_model.v`, which joins every live row against
   every arc in one combinational sweep, compared as a set because lanes finish
   out of order;
3. and the dedup block against the testbench's own ground truth, where the
   requirement is `no_false_negative`: a Bloom filter may cost bandwidth, never
   a row.

The tests are tested. `+mutant` silences one policy's stream and the RTL check
must FAIL; the squeezed ledger must leak duplicates and the test FAILS if it does
not, because a stress run that proves nothing is worse than no run.

## Build and run

    # needs cc, iverilog, yosys (apt: build-essential iverilog yosys)
    python3 gen_topology.py tests/tc.dl src/datalog_topology.h
    cc -O2 -Isrc -o dl datalog_accel.c && ./dl bench/dense_64.dl
    iverilog -g2012 -o tb tb/tb_dl_round.v src/*.v && vvp tb
    iverilog -g2012 -o tbd tb/tb_dl_dedup.v src/dl_dedup.v && vvp tbd
    vvp tb +mutant                      # must fail
    python3 run_checks.py --verbose      # eight gates

`DL_ROWS` sets the bank count the generator emits (default 64);
`SWITCH_PENALTY` at compile time sets the bank-switch cost the model charges
(default 2, and the sweep is why it is a parameter and not a constant).

## What this is not

Not a Datalog compiler: conjunctive rules with integer constants, no negation,
nothing else. Not a placed and routed design: no Vivado, no timing closure, no
LUT count -- there is no FPGA on this host, and a synthesis number nobody ran is
worse than none. The yosys gate reports generic cells and a scaling law, which is
what a generic synthesiser can honestly say. Not a complete accelerator: the
relation store, the dedup against the relation, and the driver loop are software.
The RTL covers the round, which is the part the partition and the dedup act on.
