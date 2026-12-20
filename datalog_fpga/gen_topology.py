"""Compile a Datalog program into a hardware topology.

The accelerator's job is the recursive fixpoint: repeatedly join the delta of
the recursive relation against the rule body until nothing new appears. The
interesting engineering question is not the join -- that is a nested loop -- but
the partition: rows of the relation are split across SRAM banks, and banks are
assigned to worker slots. That assignment decides both the load balance and how
much of a worker's work touches data another worker owns.

Three policies are emitted, because they disagree:

  up    -- bank i to worker i: maximal locality, worst balance (worker 0 owns a
           contiguous prefix of the row space).
  down  -- bank i to worker (i mod W): balanced by construction, and every
           worker reads a neighbour's output every round.
  chunk -- contiguous blocks of ceil(B/W) banks: a compromise whose imbalance is
           bounded by one block.

Domains are measured, not assumed: each column's width is the smallest W bits
holding every constant that can appear in it, taken from the program text.
The header is plain C so the same numbers drive the software model, the C
kernel and (by construction) any RTL that includes it -- the topology can be
argued about before a line of Verilog exists.
"""
import json
import math
import os
import sys

from datalog import parse_program, arity_of, recursive_preds


def constants_of(atoms):
    out = set()
    for a in atoms:
        for kind, v in a.args:
            if kind == "const":
                out.add(v)
    return out


def domain_width(values, floor_bits=4, cap=32):
    """Smallest width in bits that holds every value, never below floor_bits."""
    if not values:
        return floor_bits
    hi = max(abs(v) for v in values)
    bits = 1
    while (1 << bits) - 1 < hi:
        bits += 1
    return max(floor_bits, min(cap, bits))


def analyse(program_text, workers=4):
    rules, facts = parse_program(program_text)
    ar = arity_of(rules, facts)
    recursive = recursive_preds(rules)
    consts = {}
    for pred in sorted(ar):
        atoms = [f for f in facts if f.pred == pred]
        for r in rules:
            for a in [r.head] + r.body:
                if a.pred == pred:
                    atoms.append(a)
        widths = []
        for k in range(ar[pred]):
            vals = set()
            for a in atoms:
                if k < len(a.args) and a.args[k][0] == "const":
                    vals.add(a.args[k][1])
            widths.append(domain_width(vals))
        nconst = len(consts_of_pred(facts, rules, pred))
        rows = int(os.environ.get("DL_ROWS", "64"))
        consts[pred] = {"arity": ar[pred], "cols": widths, "rows": rows,
                        "distinct_constants": nconst}
    return {"rules": rules, "facts": facts, "arity": ar,
            "recursive": recursive, "relations": consts, "workers": workers}


def consts_of_pred(facts, rules, pred):
    vals = set()
    for f in facts:
        if f.pred == pred:
            for kind, v in f.args:
                if kind == "const":
                    vals.add(v)
    for r in rules:
        for a in [r.head] + r.body:
            if a.pred == pred:
                for kind, v in a.args:
                    if kind == "const":
                        vals.add(v)
    return vals


def assignments(banks, workers, run=4, cost=None):
    """Three ways to give banks to workers, and they must disagree.

    up     contiguous blocks: a worker owns a run of consecutive banks, so it
           never switches, but the expensive rows all land in the last block.
    down   round robin one bank at a time: balance by construction, a switch
           on every single row.
    chunk  runs of `run` consecutive banks, handed round robin: locality that
           survives inside a run, balance that survives across runs.
    cost   list scheduling: sort the banks by their join cost, largest first, and
           give each to the least loaded worker (LPT, Graham 1969). This is the
           scheduler every load-balancing graph engine ends up with, and it is
           the one policy that can beat both of the static ones on a skewed
           workload -- at the price of a scatter, which costs bank switches.
           The RTL reads this map through a port instead of a formula, because a
           table computed from the data is not expressible as a function of the
           index.
    """
    cost = cost or [1] * banks
    block = max(1, -(-banks // workers))
    up = [min(workers - 1, i // block) for i in range(banks)]
    down = [i % workers for i in range(banks)]
    chunk = [(i // run) % workers for i in range(banks)]
    lpt = [0] * banks
    load = [0] * workers
    for b in sorted(range(banks), key=lambda j: (-cost[j], j)):
        w = min(range(workers), key=lambda k: (load[k], k))
        lpt[b] = w
        load[w] += cost[b]
    return {"up": up, "down": down, "chunk": chunk, "cost": lpt}


def emit_header(an, path, policy="up", cost=None):
    rel = an["recursive"][0]
    info = an["relations"][rel]
    banks = info["rows"]
    W = an["workers"]
    asg = assignments(banks, W, cost=cost)
    L = ["/* generated by gen_topology.py -- do not edit */",
         "#ifndef DATALOG_TOPOLOGY_H", "#define DATALOG_TOPOLOGY_H", "",
         "#define DL_ROWS %d" % banks,
         "#define DL_COLS %d" % info["arity"],
         "#define DL_WORKERS %d" % W,
         "#define DL_SEMINAIVE 1",
         ""]
    L.append("static const int dl_domain_bits[DL_COLS] = {%s};"
             % ", ".join(map(str, info["cols"])))
    for name, vec in asg.items():
        L.append("static const int dl_bank_worker_%s[DL_ROWS] = {%s};"
                 % (name, ", ".join(map(str, vec))))
    L.append("static const int dl_bank_count = DL_ROWS;")
    L.append("static const int dl_npolicies = %d;" % len(asg))
    L.append("static const int dl_policy = %d; /* %s */" % (
        list(asg).index(policy), policy))
    L += ["", "#endif"]
    open(path, "w").write("\n".join(L) + "\n")
    return path


def emit_json(an, path, cost=None):
    doc = {
        "workers": an["workers"],
        "recursive": an["recursive"],
        "relations": an["relations"],
        "assignments": {k: v for k, v in assignments(
            an["relations"][an["recursive"][0]]["rows"], an["workers"],
            cost=cost).items()},
    }
    json.dump(doc, open(path, "w"), indent=2)
    return path


def row_costs(program_text, banks):
    """Join cost of each row of the recursive relation, in the same units the C
    model charges: 1 + out-degree of the row's target. Rows here are the arcs
    themselves (row b = arc b), which is exactly how the model streams them."""
    rules, facts = parse_program(program_text)
    arcs = [(a.args[0][1], a.args[1][1]) for a in facts
            if a.pred == "arc" and len(a.args) == 2]
    outdeg = {}
    for (u, v) in arcs:
        outdeg[u] = outdeg.get(u, 0) + 1
    cost = [1 + outdeg.get(v, 0) for (u, v) in arcs][:banks]
    while len(cost) < banks:
        cost.append(1)
    return cost


if __name__ == "__main__":
    prog = open(sys.argv[1] if len(sys.argv) > 1 else "tests/tc.dl").read()
    w = int(os.environ.get("DL_WORKERS", "4"))
    an = analyse(prog, w)
    print(json.dumps({"recursive": an["recursive"],
                      "relations": an["relations"],
                      "workers": w}, indent=2))
    ts = sys.argv[1] if len(sys.argv) > 1 else "tests/tc.dl"
    text = open(ts).read()
    cost = row_costs(text, int(os.environ.get("DL_ROWS", "64")))
    out = sys.argv[2] if len(sys.argv) > 2 else "src/datalog_topology.h"
    emit_header(an, out, cost=cost)
