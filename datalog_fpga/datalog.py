"""A tiny Datalog front end: facts, rules, and a reference semi-naive engine.

Vocabulary kept deliberately small: conjunctive rules, variables and integer
constants, no negation, no aggregation. That is enough for the recursive
transitive closure this accelerator is built around, and small enough that the
reference engine can be read in one sitting -- which matters, because it is the
oracle every hardware number is checked against.

One simplification, stated plainly: the engine distinguishes *recursive*
predicates (those that appear in the body of a rule defining themselves) and
evaluates them to a fixpoint with delta propagation. Rules that mention no
recursive predicate are applied once, in order of definition.
"""
import re
from collections import defaultdict

TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*|-?\d+|:-|[(),.]")


class Atom:
    __slots__ = ("pred", "args")

    def __init__(self, pred, args):
        self.pred = pred
        self.args = args                      # [('var', name) | ('const', int)]

    def __repr__(self):
        return "%s(%s)" % (self.pred, ",".join(
            a[1] if a[0] == "var" else str(a[1]) for a in self.args))


class Rule:
    __slots__ = ("head", "body")

    def __init__(self, head, body):
        self.head, self.body = head, body

    def __repr__(self):
        return "%s :- %s." % (self.head, ", ".join(map(repr, self.body)))


def parse_program(text):
    toks = TOKEN.findall(text)
    i, rules, facts = 0, [], []

    def atom():
        nonlocal i
        pred = toks[i]; i += 1
        assert toks[i] == "(", "expected ( after %s" % pred
        i += 1
        args = []
        while toks[i] != ")":
            if toks[i] == ",":
                i += 1
                continue
            t = toks[i]
            args.append(("const", int(t)) if re.fullmatch(r"-?\d+", t) else ("var", t))
            i += 1
        i += 1
        return Atom(pred, args)

    while i < len(toks):
        head = atom()
        if toks[i] == ".":
            i += 1
            facts.append(head)
        else:
            assert toks[i] == ":-", toks[i]
            i += 1
            body = [atom()]
            while toks[i] != ".":
                assert toks[i] == ",", toks[i]
                i += 1
                body.append(atom())
            i += 1
            rules.append(Rule(head, body))
    return rules, facts


def arity_of(rules, facts):
    a = {}
    for f in facts:
        a[f.pred] = max(a.get(f.pred, 0), len(f.args))
    for r in rules:
        for at in [r.head] + r.body:
            a[at.pred] = max(a.get(at.pred, 0), len(at.args))
    return a


def recursive_preds(rules):
    return sorted({r.head.pred for r in rules
                   if any(a.pred == r.head.pred for a in r.body)})


def _join(rule, db, delta, delta_atom):
    """One pass of the rule body; `delta_atom` (an Atom object) reads the delta."""
    idx = [k for k, a in enumerate(rule.body) if a is delta_atom]
    out = set()

    def walk(i, env):
        if i == len(rule.body):
            out.add(tuple(env[v] if k == "var" else v for k, v in rule.head.args))
            return
        a = rule.body[i]
        src = delta[a.pred] if idx and i == idx[0] else db[a.pred]
        for tup in src:
            if len(tup) != len(a.args):
                continue
            nb, ok = dict(env), True
            for (k, v), val in zip(a.args, tup):
                if k == "const":
                    if val != v:
                        ok = False
                        break
                elif v in nb:
                    if nb[v] != val:
                        ok = False
                        break
                else:
                    nb[v] = val
            if ok:
                walk(i + 1, nb)

    walk(0, {})
    return out


def semi_naive(rules, facts):
    """Evaluate to fixpoint. Returns {pred: set(tuple)}."""
    db = defaultdict(set)
    for f in facts:
        db[f.pred].add(tuple(a[1] for a in f.args if a[0] == "const"))
    rec = set(recursive_preds(rules))
    rec_rules = [r for r in rules if r.head.pred in rec]
    plain_rules = [r for r in rules if r.head.pred not in rec]

    for r in plain_rules:                       # non-recursive: applied once
        db[r.head.pred] |= _join(r, db, defaultdict(set), None)

    for r in rec_rules:                         # round 0: no delta, full scan
        db[r.head.pred] |= _join(r, db, defaultdict(set), None)

    delta = {p: set(db[p]) for p in rec}
    while any(delta.values()):
        new_delta = defaultdict(set)
        for r in rec_rules:
            positions = [a for a in r.body if a.pred in rec]
            if not positions:                   # base rule: already fully applied
                continue
            for a in positions:                 # one delta atom at a time
                for t in _join(r, db, delta, a):
                    if t not in db[r.head.pred]:
                        new_delta[r.head.pred].add(t)
        for p, s in new_delta.items():
            db[p] |= s
        delta = {p: set(new_delta[p]) for p in rec}
    return db


def reachable(rules, facts, pred, src=1):
    db = semi_naive(rules, facts)
    return sorted(y for (x, y) in db[pred] if x == src)
