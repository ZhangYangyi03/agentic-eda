"""How much does a bank switch cost, before locality stops paying?

The three partition policies differ on exactly one trade: `down` balances the
queue and pays a switch per row, `up` keeps locality and leaves the expensive
tail to the last worker. Whichever wins depends on the switch penalty, and the
penalty is a property of the memory system, not of this code. So sweep it and
print the full table -- the crossover is the interesting number, and asserting a
winner instead would hide it.

    python bench/sweep_penalty.py            # [0, 2, 4, 8, 16]
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PENALTIES = [int(x) for x in os.environ.get("PENALTIES", "0,2,4,8,16").split(",")]
GRAPHS = ["chain_128", "layered_8", "skew_120", "fanin_120", "dense_64"]


def build(src, exe, pen):
    cc = next(c for c in ("cc", "gcc", "clang") if _which(c))
    return subprocess.run([cc, "-O2", "-DSWITCH_PENALTY=%d" % pen,
                           "-I" + os.path.join(ROOT, "src"), "-o", exe, src],
                          capture_output=True, text=True)


def _which(name):
    from shutil import which
    return which(name)


def parse(out):
    d = {}
    for line in out.splitlines():
        p = line.split()
        if len(p) == 4 and p[0] in ("up", "down", "chunk", "lpt"):
            d[p[0]] = int(p[2])
    return d


def main():
    src = os.path.join(ROOT, "datalog_accel.c")
    if not _which("cc") and not _which("gcc") and not _which("clang"):
        print("no C compiler on this host -- nothing measured")
        return 2
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "dl")
        for pen in PENALTIES:
            r = build(src, exe, pen)
            if r.returncode != 0:
                print("build failed at penalty %d: %s" % (pen, r.stderr[-300:]))
                return 2
            for g in GRAPHS:
                path = os.path.join(HERE, g + ".dl")
                if not os.path.exists(path):
                    continue
                t = subprocess.run([exe, path], capture_output=True, text=True,
                                   timeout=600)
                rows[(pen, g)] = parse(t.stdout)

    pol = ["up", "down", "chunk", "lpt"]
    print("%-8s %-12s %8s %8s %8s %6s %6s" % ("penalty", "graph", *pol, "best"))
    for pen in PENALTIES:
        for g in GRAPHS:
            v = rows.get((pen, g))
            if not v:
                continue
            best = min(v, key=v.get)
            print("%-8d %-12s %8d %8d %8d %6d %6s"
                  % (pen, g, v["up"], v["down"], v["chunk"], v.get("lpt", -1), best))
    wins = {}
    for (pen, g), v in rows.items():
        wins.setdefault(min(v, key=v.get), 0)
        wins[min(v, key=v.get)] += 1
    print("\nwins:", ", ".join("%s=%d" % kv for kv in sorted(wins.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
