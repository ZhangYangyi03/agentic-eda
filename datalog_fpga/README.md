# datalog_fpga

An FPGA accelerator for the recursive part of Datalog inference -- the fixpoint,
not the compiler.

The workload is the rule shape recursion always reduces to:

    path(x,y) :- arc(x,y).
    path(x,y) :- path(x,z), arc(z,y).

Every round joins the delta of `path` against `arc` and keeps what is new, until
nothing new appears. On an FPGA that is one job repeated many times: stream rows
of the relation into banks, have each worker lane join the rows it owns, merge,
dedup, repeat. The join itself is a nested loop and there is nothing clever to
say about it. The part that decides whether the machine is fast is the
**partition** -- which bank goes to which lane -- and the partition is where this
directory spends its effort and where its numbers come from.

## What is here

    datalog.py            parser + indexed semi-naive reference engine (the oracle)
    gen_topology.py       program -> column widths, bank count, three bank->lane maps
    src/datalog_topology.h  generated: the maps, as C the RTL and the model share
    datalog_accel.c       software model of the accelerator: same fixpoint, same
                          partition, and it COUNTS the cycles each policy costs
    src/dl_join_lane.v    one worker lane, CSR arc relation, start/busy/done
    src/datalog_accel_top.v  W lanes + round-robin arbiter
    src/dl_rule_model.v   pure Verilog model of one round (deliberately slow oracle)
    tb/tb_dl_round.v      lane stream == model stream, all three policies + a mutant
    bench/gen_graphs.py   five graph shapes, deterministic, no RNG at run time
    bench/sweep_penalty.py  the cost table over the switch penalty
    run_checks.py         one command, six gates, CI entry point

Nothing here fabricates a speedup. The RTL does one round, not the fixpoint: the
dedup and the round loop live in the driver, and the testbench header says so
instead of pretending the block closes the loop.

## Measured, on this host

`python datalog_fpga/run_checks.py --verbose`:

    reference  ok        hand-written closure answer, 15 pairs, exact match
    topology   ok        each policy covers every bank, every lane busy, and the
                         three policies are pairwise distinct
    c-model    ok        semi-naive accelerator model == naive triple loop on all
                         five graphs (0 mismatches), per policy
    rtl        ok        iverilog: three policies match the Verilog model exactly,
                         0 duplicate candidates, and +mutant (one policy's output
                         silenced) is caught -- so the test can fail
    cost       ok        table below
    no-drift   ok        the checked-in header is byte-identical to what the
                         generator emits today

Cost table, `python bench/sweep_penalty.py` -- cycles of the slowest worker per
round, summed over the whole fixpoint, 64 banks, 4 lanes, 1,000-ish rows streamed
per round:

    penalty  graph              up     down    chunk   best
    0        chain_128        4800     4106     4260   down
    0        layered_8         895      757      810   down
    0        skew_120         4320     3610     3736   down
    0        fanin_120        4335     4203     4223   down
    0        dense_64         3832     3805     3763  chunk
    2        chain_128        4800     7896     5020     up
    2        layered_8         895     1247      908     up
    2        skew_120         4320     6936     4402     up
    2        fanin_120        4335     7600     4901     up
    2        dense_64         3832     5491     4099     up
    8        dense_64         3832    10549     5107     up

wins: chunk=1, down=4, up=20

Read that honestly. With a free bank switch, round-robin wins on 4 of 5 shapes.
From a penalty of 2 cycles onward, contiguous blocks win everywhere, because on
these graphs every row costs about the same and locality is the whole story.
`dense_64` is the shape where row costs actually differ, and even there a
2-cycle switch flips it. So the result is not "round-robin is bad"; it is that
**the partition is decided by the memory system, and a fixed policy cannot be
right for both ends of that trade**. That is what the header makes swappable:
`POL` is a synthesis parameter, and the cost model reads the same numbers.

## The one claim worth defending

A smaller circuit that computes the wrong function is not progress, and neither
is a faster accelerator that misses a row. So the accelerator's answer is
checked twice, against two oracles that share no code:

1. `datalog_accel.c` against the naive `O(n^3)` closure, for every policy, on
   every graph -- the mismatches column, and it is a hard fail in the exit code.
2. the RTL lane against `dl_rule_model.v`, which joins every live row against
   every arc in one combinational sweep, as a set comparison because lanes
   finish out of order.

And the tests are tested: `+mutant` silences one policy's output stream and the
RTL check must FAIL, which is the only evidence that the PASS means anything.

## Build and run

    # needs cc and iverilog (apt: build-essential iverilog)
    python3 gen_topology.py tests/tc.dl src/datalog_topology.h
    cc -O2 -Isrc -o dl datalog_accel.c && ./dl bench/chain_128.dl
    iverilog -g2012 -o tb tb/tb_dl_round.v src/*.v && vvp tb
    vvp tb +mutant                      # must fail
    python3 run_checks.py --verbose      # all of the above, six gates

`DL_ROWS` in the environment sets the bank count the generator emits (default
64); `SWITCH_PENALTY` at compile time sets the bank-switch cost the model charges
(default 2, and the sweep above is why it is a parameter and not a constant).

## What this is not

Not a Datalog compiler: the front end takes conjunctive rules with integer
constants and no negation, and nothing else. Not a placed and routed design: no
Vivado, no timing closure, no LUT count -- there is no FPGA on this host and a
synthesis number nobody ran is worse than none. Not a full accelerator: the
relation store, the dedup and the driver loop are software. The RTL covers the
round, which is the part the partition acts on.
