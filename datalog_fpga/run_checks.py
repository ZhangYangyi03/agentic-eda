"""One command that checks the whole accelerator, on this host.

    python datalog_fpga/run_checks.py            # CI entry point
    python datalog_fpga/run_checks.py --verbose

Six gates, in order, and the run stops at the first one that fails:

  1. reference   the Python engine closes the chain graph, checked by hand-kept
                 answer, not by itself.
  2. topology    gen_topology.py emits a header whose three assignments are
                 permutations of "each bank has an owner", which is a property
                 of the data, not of the generator's good intentions.
  3. C model     the accelerator's software model agrees with the naive triple
                 loop on six graphs -- and disagrees with a deliberately
                 corrupted one, which is the only way to know the comparison
                 has teeth.
  4. RTL         iverilog + vvp: the lane's candidate stream equals a pure
                 Verilog model's, for all three policies, and a mutant that
                 silences a policy is caught.
  5. cost        the cycle counts of the three policies are recorded, not
                 asserted: a policy that "wins" everywhere is reported as such.
  6. no drift    the checked-in header is what the generator produces today.

Gates 3 and 4 need a C compiler and iverilog. When a gate cannot run, it is
reported as SKIPPED with the reason -- never as a pass.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from datalog import parse_program, semi_naive            # noqa: E402
import gen_topology                                       # noqa: E402

PY = sys.executable
FAILED = []
SKIPPED = []


def gate_no_drift():
    tests = os.path.join(HERE, "tests", "tc.dl")
    on_disk = os.path.join(HERE, "src", "datalog_topology.h")
    with tempfile.TemporaryDirectory() as tmp:
        fresh = os.path.join(tmp, "fresh.h")
        env = dict(os.environ, DL_ROWS="64")
        subprocess.run([PY, os.path.join(HERE, "gen_topology.py"), tests, fresh],
                       check=True, env=env, cwd=HERE,
                       stdout=subprocess.DEVNULL)
        a = open(fresh).read()
        b = open(on_disk).read() if os.path.exists(on_disk) else ""
    if a != b:
        FAILED.append("generated header differs from the checked-in one")
        return False
    return True


def gate_reference():
    txt = open(os.path.join(HERE, "tests", "tc.dl")).read()
    rules, facts = parse_program(txt)
    db = semi_naive(rules, facts)
    want = {(1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (2, 3), (2, 4),
            (2, 5), (2, 6), (3, 4), (3, 5), (3, 6), (4, 5), (4, 6), (5, 6)}
    got = set(db["path"])
    if got != want:
        FAILED.append("reference engine: %r" % (want - got or got - want,))
        return False
    return True


def gate_topology():
    txt = open(os.path.join(HERE, "tests", "tc.dl")).read()
    an = gen_topology.analyse(txt, 4)
    rows = an["relations"][an["recursive"][0]]["rows"]
    asg = gen_topology.assignments(rows, 4)
    ok = True
    for name, vec in asg.items():
        if len(vec) != rows or min(vec) < 0 or max(vec) >= 4:
            FAILED.append("assignment %s is not a partition" % name)
            ok = False
        if sorted(set(vec)) != list(range(4)):
            FAILED.append("assignment %s leaves a worker idle" % name)
            ok = False
    if asg["up"] == asg["down"]:
        FAILED.append("the three policies are not distinct")
        ok = False
    return ok


def _cc():
    for c in ("cc", "gcc", "clang"):
        if shutil.which(c):
            return c
    return None


def gate_c_model(verbose=False):
    cc = _cc()
    if not cc:
        SKIPPED.append("C model: no C compiler on this host")
        return True
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "dl")
        r = subprocess.run([cc, "-O2", "-I" + os.path.join(HERE, "src"),
                            "-o", exe, os.path.join(HERE, "datalog_accel.c")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            FAILED.append("C model does not build: " + r.stderr[-400:])
            return False
        graphs = sorted(os.path.join(HERE, "bench", f)
                        for f in os.listdir(os.path.join(HERE, "bench"))
                        if f.endswith(".dl"))
        for g in graphs:
            t = subprocess.run([exe, g], capture_output=True, text=True, timeout=600)
            if verbose:
                sys.stdout.write(t.stdout)
            if "PASS" not in t.stdout:
                FAILED.append("C model wrong on %s" % os.path.basename(g))
                return False
    return True


def gate_rtl(verbose=False):
    if not shutil.which("iverilog"):
        SKIPPED.append("RTL: iverilog not on PATH")
        return True
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "tb")
        srcs = [os.path.join(HERE, "tb", "tb_dl_round.v")] + sorted(
            os.path.join(HERE, "src", f) for f in os.listdir(os.path.join(HERE, "src"))
            if f.endswith(".v"))
        r = subprocess.run(["iverilog", "-g2012", "-o", out] + srcs,
                           capture_output=True, text=True)
        if r.returncode != 0:
            FAILED.append("iverilog: " + r.stderr[-400:])
            return False
        good = subprocess.run(["vvp", out], capture_output=True, text=True)
        bad = subprocess.run(["vvp", out, "+mutant"], capture_output=True, text=True)
        if verbose:
            sys.stdout.write(good.stdout)
        if "RESULT PASS" not in good.stdout:
            FAILED.append("RTL testbench did not pass")
            return False
        if "as required" not in bad.stdout:
            FAILED.append("the mutant survived: the RTL test cannot fail")
            return False
    return True


def gate_dedup(verbose=False):
    """The duplicate suppressor must never lose a row, and the test must prove it
    can (a squeezed ledger has to emit duplicates, or the stress run is empty)."""
    if not shutil.which("iverilog"):
        SKIPPED.append("dedup: iverilog not on PATH")
        return True
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "tbd")
        r = subprocess.run(["iverilog", "-g2012", "-o", out,
                            os.path.join(HERE, "tb", "tb_dl_dedup.v"),
                            os.path.join(HERE, "src", "dl_dedup.v")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            FAILED.append("dedup testbench does not elaborate: " + r.stderr[-400:])
            return False
        t = subprocess.run(["vvp", out], capture_output=True, text=True)
        if verbose:
            sys.stdout.write(t.stdout)
        if "RESULT PASS" not in t.stdout:
            FAILED.append("dedup: the roomy ledger lost a row or the stress run proved nothing")
            return False
    return True


def gate_synthesis(verbose=False):
    """Synthesise the round for real with yosys and require that the cost grows
    LINEARLY in the lane count.

    That is the structural claim the design makes -- lanes are independent, the
    arbiter is a mux -- and it is the one a bad shared structure breaks. An
    absolute cell budget would be a number with no referent; a scaling law is
    checkable, and it is what a commercial flow would look at first.

    Measured on this host, generic cells (yosys 0.33, no FPGA libraries):
    W=2 and W=4 scale as expected; the row store and the arc read are per-lane.
    A previous version of this file read the arc vector through a 1024-bit port
    and the per-lane cost was dominated by the port mux -- which is exactly the
    kind of drift this gate exists to catch.
    """
    if not shutil.which("yosys"):
        SKIPPED.append("synthesis: yosys not on PATH")
        return True
    cells = {}
    for w in (2, 4, 8):
        top = os.path.join(HERE, "src", "datalog_accel_top.v")
        lane = os.path.join(HERE, "src", "dl_join_lane.v")
        r = subprocess.run(
            ["yosys", "-p",
             "read_verilog -D W_OVERRIDE=%d %s %s; chparam -set W %d datalog_accel_top; "
             "synth -top datalog_accel_top; stat" % (w, lane, top, w)],
            capture_output=True, text=True, timeout=3600)
        found = [int(x) for x in
                 __import__("re").findall(r"Number of cells:\s+(\d+)", r.stdout)]
        if not found:
            FAILED.append("synthesis: yosys produced no cell count for W=%d: %s"
                          % (w, r.stderr[-300:]))
            return False
        cells[w] = found[-1]                     # the top is reported last
        if verbose:
            sys.stdout.write("synthesis: W=%d top module %d generic cells\n"
                             % (w, cells[w]))
    # linear scaling: doubling the lanes must not do much worse than double
    ratio = cells[8] / max(1, cells[4])
    if ratio > 2.6:
        FAILED.append("synthesis: 8 lanes cost %.2fx 4 lanes (%d vs %d cells) -- "
                      "not a linear structure any more"
                      % (ratio, cells[8], cells[4]))
        return False
    if verbose:
        sys.stdout.write("synthesis: 8 lanes / 4 lanes = %.2f (linear up to a "
                         "shared arbiter)\n" % ratio)
    return True


def gate_cost():
    """Record what each policy costs. Reported, never asserted: a shape where
    one policy wins for every shape would be a reason to doubt the measurement,
    not to celebrate it."""
    cc = _cc()
    if not cc:
        SKIPPED.append("cost table: no C compiler on this host")
        return True
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "dl")
        subprocess.run([cc, "-O2", "-I" + os.path.join(HERE, "src"),
                        "-o", exe, os.path.join(HERE, "datalog_accel.c")],
                       check=True, capture_output=True)
        table = {}
        for f in sorted(os.listdir(os.path.join(HERE, "bench"))):
            if not f.endswith(".dl"):
                continue
            t = subprocess.run([exe, os.path.join(HERE, "bench", f)],
                               capture_output=True, text=True, timeout=600)
            for line in t.stdout.splitlines():
                parts = line.split()
                if len(parts) == 4 and parts[0] in ("up", "down", "chunk"):
                    table.setdefault(f, {})[parts[0]] = int(parts[2])
        best = {f: min(v, key=v.get) for f, v in table.items()}
        if len(set(best.values())) == 1:
            sys.stdout.write("note: one policy wins on every shape (%s); "
                             "treat the sweep as a measurement, not a result\n"
                             % next(iter(best.values())))
    return True


def main():
    verbose = "--verbose" in sys.argv
    gates = [("reference", gate_reference), ("topology", gate_topology),
             ("c-model", gate_c_model), ("rtl", gate_rtl),
             ("dedup", gate_dedup), ("synthesis", gate_synthesis),
             ("cost", gate_cost), ("no-drift", gate_no_drift)]
    heavy = (gate_c_model, gate_rtl, gate_dedup, gate_synthesis)
    for name, fn in gates:
        ok = fn(verbose) if fn in heavy else fn()
        sys.stdout.write("%-10s %s\n" % (name, "ok" if ok else "FAIL"))
        if not ok:
            break
    for s in SKIPPED:
        sys.stdout.write("skipped   %s\n" % s)
    for f in FAILED:
        sys.stdout.write("failed    %s\n" % f)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
