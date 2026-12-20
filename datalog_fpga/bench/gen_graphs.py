"""Generate the graph shapes the accelerator is benchmarked on.

Three shapes, each chosen because a different partition policy should like it:

  chain    -- arc(i, i+1): every row costs the same, locality is everything.
  layered  -- 8 layers of 16 nodes, dense between adjacent layers: a long
              recursion, the closure grows quadratically.
  skew     -- one hub with 40 outgoing arcs plus a chain: rows are wildly
              unequal, which is where balancing should finally pay.

Nothing is random: the file is a function of (shape, size) so a number measured
today can be argued with tomorrow.
"""
import os
import sys


def chain(n):
    return [(i, i + 1) for i in range(n - 1)]


def layered(layers=8, width=16, seed=7):
    arcs = []
    for L in range(layers - 1):
        for i in range(width):
            for j in range(width):
                if (i * 31 + j * 17 + L * 7) % seed == 0:
                    arcs.append((L * width + i, (L + 1) * width + j))
    return arcs


def skew(n=120, hub=0, fan=40):
    """A hub on the SOURCE side: many arcs leave node 0. Its rows are cheap to
    join (cost depends on the target's out-degree), so this shape tests whether
    a policy can be fooled by degree that never lands in a row."""
    arcs = [(i, i + 1) for i in range(n - 1)]
    for k in range(fan):
        arcs.append((hub, 2 + 2 * k))
    return arcs


def fanin(n=120, hub=64, fan=40):
    """The same hub on the TARGET side: 40 arcs point into one node, so every
    row (x, hub) costs 40 join steps. Those rows are the ones a partition can
    pile onto one worker, which is the case balancing is supposed to fix."""
    arcs = [(i, i + 1) for i in range(n - 1)]
    for k in range(fan):
        arcs.append((2 * k, hub))
    return arcs


def dense(n=64, m=180):
    """Every other shape here has rows of EQUAL cost, because cost is the
    out-degree of the row's target and chain/skew/fanin never aim at a busy
    node. This one does: a deterministic LCG scatters m arcs over n nodes, so
    out-degrees range from 0 to about 8 and some rows cost nine times what
    others do. It is the only shape where the balance half of the trade can
    actually bite, which is why the cost sweep needs it to be a fair test."""
    # high bits, not low: an LCG's low bits have a short period, and using
    # them produced 20 arcs that looked like 180 (measured, not assumed)
    out, x, seen = [], 12345, set()
    while len(out) < m:
        x = (1103515245 * x + 12345) & 0x7FFFFFFF
        a = (x >> 16) % n
        x = (1103515245 * x + 12345) & 0x7FFFFFFF
        b = (x >> 16) % n
        if a != b and (a, b) not in seen:
            seen.add((a, b))
            out.append((a, b))
    return out


SHAPES = {"chain": chain, "layered": layered, "skew": skew, "fanin": fanin,
          "dense": dense}


def write(shape, size, path):
    arcs = SHAPES[shape](size)
    with open(path, "w") as f:
        f.write(".decl arc(x: int, y: int)\n.decl path(x: int, y: int)\n")
        for a, b in arcs:
            f.write("arc(%d,%d).\n" % (a, b))
        f.write("path(x,y) :- arc(x,y).\n")
        f.write("path(x,y) :- path(x,z), arc(z,y).\n")
    return arcs


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "bench"
    for shape, size in (("chain", 128), ("layered", 8), ("skew", 120),
                        ("fanin", 120), ("dense", 64)):
        p = os.path.join(out, "%s_%d.dl" % (shape, size))
        arcs = write(shape, size, p)
        print(p, len(arcs), "arcs")
