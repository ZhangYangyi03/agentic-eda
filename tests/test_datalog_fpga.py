"""The accelerator's own gates, as unittest, so `python -m unittest discover`
picks them up next to the manifest chain tests.

The heavy gates (C model, iverilog, cost table) live in datalog_fpga/run_checks.py
because they need a compiler; the two that need nothing but Python are here, and
they are the two that would rot silently: the reference engine's answer and the
generator's header staying in step with what is checked in.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "datalog_fpga"))

from datalog import parse_program, semi_naive        # noqa: E402
import gen_topology                                  # noqa: E402


class TestDatalogReference(unittest.TestCase):
    def test_chain_closure(self):
        txt = open(os.path.join(ROOT, "datalog_fpga", "tests", "tc.dl")).read()
        rules, facts = parse_program(txt)
        want = {(1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (2, 3), (2, 4),
                (2, 5), (2, 6), (3, 4), (3, 5), (3, 6), (4, 5), (4, 6), (5, 6)}
        self.assertEqual(set(semi_naive(rules, facts)["path"]), want)

    def test_cyclic_graph_terminates(self):
        txt = ("arc(1,2). arc(2,3). arc(3,1).\n"
               "path(x,y) :- arc(x,y).\n"
               "path(x,y) :- path(x,z), arc(z,y).\n")
        rules, facts = parse_program(txt)
        db = semi_naive(rules, facts)
        self.assertEqual(len(db["path"]), 9)      # 3 nodes, complete closure


class TestTopology(unittest.TestCase):
    def setUp(self):
        txt = open(os.path.join(ROOT, "datalog_fpga", "tests", "tc.dl")).read()
        self.an = gen_topology.analyse(txt, 4)
        self.rows = self.an["relations"][self.an["recursive"][0]]["rows"]

    def test_every_policy_covers_every_bank(self):
        asg = gen_topology.assignments(self.rows, 4)
        for name, vec in asg.items():
            self.assertEqual(len(vec), self.rows, name)
            self.assertEqual(sorted(set(vec)), [0, 1, 2, 3], name)

    def test_policies_are_distinct(self):
        asg = gen_topology.assignments(self.rows, 4)
        self.assertNotEqual(asg["up"], asg["down"])
        self.assertNotEqual(asg["up"], asg["chunk"])
        self.assertNotEqual(asg["down"], asg["chunk"])

    def test_cost_map_balances_a_skewed_workload(self):
        # 8 banks, 2 workers, one bank ten times the cost of the others: the LPT
        # schedule must give the expensive bank its own worker, which is the
        # whole reason it exists and the thing a static map cannot do
        cost = [10] + [1] * 7
        asg = gen_topology.assignments(8, 2, cost=cost)
        self.assertEqual(asg["cost"][0], 0)
        self.assertEqual(sum(1 for w in asg["cost"] if w == 1), 7)

    def test_cost_map_covers_every_bank(self):
        txt = open(os.path.join(ROOT, "datalog_fpga", "tests", "tc.dl")).read()
        cost = gen_topology.row_costs(txt, self.rows)
        asg = gen_topology.assignments(self.rows, 4, cost=cost)
        self.assertEqual(sorted(set(asg["cost"])), [0, 1, 2, 3])

    def test_header_on_disk_matches_generator(self):
        import tempfile
        on_disk = os.path.join(ROOT, "datalog_fpga", "src", "datalog_topology.h")
        if not os.path.exists(on_disk):
            self.skipTest("header not generated")
        old = os.environ.get("DL_ROWS")
        os.environ["DL_ROWS"] = "64"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                fresh = os.path.join(tmp, "h.h")
                gen_topology.emit_header(self.an, fresh)
                self.assertEqual(open(fresh).read(), open(on_disk).read())
        finally:
            if old is None:
                os.environ.pop("DL_ROWS", None)
            else:
                os.environ["DL_ROWS"] = old


if __name__ == "__main__":
    unittest.main()
