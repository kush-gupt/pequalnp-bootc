"""Unified exact circuit-synthesis encoder (pequalnp solver farm).

Faithful unification of the three Bluefin encoders already in use:

  * family "census"  <- rep80900.py : side-s census table, 2s input wires
    (s row wires + s column wires), NO constant wires, ROWS = s^2 one-hot
    rows, target = bits of the table integer T.  Monotone (AND/OR) only.
  * family "table"   <- sat2.py     : n-input truth table, base wires =
    n inputs + const0 + const1, ROWS = 2^n, target = bits of T.
    Modes: "mono" (AND/OR) and "gen" (AND/OR/NOT anywhere).
  * family "edge"    <- rep60243.py : edge function of a graph on n
    vertices (target row r = 1 iff some edge has both endpoints set in r),
    base wires = n inputs + const0 + const1, ROWS = 2^n.
    Modes: "mono", "onenot" (AND/OR/NOT with EXACTLY ONE not gate), and
    "gen" (AND/OR/NOT anywhere; the gate encoding is shared with "table",
    only check_mode gated it off for this family until 2026-11-30).

Encoding shape (identical to the originals, including variable allocation
order, so variable numbers match the Bluefin scripts for the same problem):
for each gate j (0-based), with nwires = NB + j available wires:
  sel1/sel2 : one-hot selector groups over the available wires
  opv       : one-hot op group (0=and, 1=or, 2=not when the mode allows)
  symmetry  : for and/or, sel1 index <= sel2 index (operand order)
  not       : forces sel2 == sel1
  vv        : one value variable per row; gate semantics tie vv to the
              selected operands' row values under the chosen op
  distinct  : the gate's row-function must differ from every earlier wire

build() returns (clauses, gates_meta) where gates_meta[j] = (sel1, sel2, opv)
lists of SAT variable numbers -- exactly what the cube splitter needs.
"""

OPS_MONO = (0, 1)        # and, or
OPS_FULL = (0, 1, 2)     # and, or, not


class Enc:
    def __init__(self):
        self.n = 0
        self.clauses = []

    def var(self):
        self.n += 1
        return self.n

    def add(self, *lits):
        self.clauses.append(list(lits))

    def onehot(self, vs):
        self.add(*vs)
        for i in range(len(vs)):
            for j in range(i + 1, len(vs)):
                self.add(-vs[i], -vs[j])


class Problem:
    """A problem spec: family + parameters. Build via make_problem()."""

    def __init__(self, family, table=None, side=6, n=6, edges=None):
        self.family = family
        if family == "census":
            self.side = side
            self.T = int(table)
            self.NIN = 2 * side
            self.NB = 2 * side              # no constant wires
            self.ROWS = side * side
            self.target = [(self.T >> r) & 1 for r in range(self.ROWS)]
        elif family == "table":
            self.n = n
            self.T = int(table)
            self.NIN = n
            self.NB = n + 2                 # inputs + const0 + const1
            self.ROWS = 1 << n
            self.target = [(self.T >> r) & 1 for r in range(self.ROWS)]
        elif family == "edge":
            self.n = n
            self.edges = [tuple(e) for e in edges]
            self.NIN = n
            self.NB = n + 2
            self.ROWS = 1 << n
            T = 0
            for r in range(self.ROWS):
                if any((r >> u) & 1 and (r >> v) & 1 for (u, v) in self.edges):
                    T |= (1 << r)
            self.T = T
            self.target = [(T >> r) & 1 for r in range(self.ROWS)]
        else:
            raise ValueError(f"unknown family {family!r}")

    # value of base wire w on row r (constant across the solve)
    def wire_const(self, w, r):
        if self.family == "census":
            u, v = divmod(r, self.side)
            if w < self.side:
                return 1 if u == w else 0
            return 1 if v == w - self.side else 0
        # table / edge: wires 0..n-1 are inputs, n is const0, n+1 is const1
        if w < self.n:
            return (r >> w) & 1
        return 0 if w == self.n else 1

    def allowed_ops(self, mode):
        if mode == "mono":
            return OPS_MONO
        if mode in ("gen", "onenot"):
            return OPS_FULL
        raise ValueError(f"unknown mode {mode!r}")

    def check_mode(self, mode):
        if self.family == "census" and mode != "mono":
            raise ValueError("census family is monotone-only")
        if self.family == "table" and mode not in ("mono", "gen"):
            raise ValueError("table family modes: mono, gen")
        if self.family == "edge" and mode not in ("mono", "onenot", "gen"):
            raise ValueError("edge family modes: mono, onenot, gen")

    def describe(self):
        d = {"family": self.family, "T": str(self.T), "rows": self.ROWS,
             "base_wires": self.NB}
        if self.family == "census":
            d["side"] = self.side
        else:
            d["n"] = self.n
        if self.family == "edge":
            d["edges"] = [list(e) for e in self.edges]
        return d


def make_problem(family, table=None, side=6, n=6, edges=None):
    return Problem(family, table=table, side=side, n=n, edges=edges)


def build(prob, k, mode):
    """Return (clauses, gates_meta). gates_meta[j] = (sel1, sel2, opv)."""
    prob.check_mode(mode)
    ops = prob.allowed_ops(mode)
    has_not = 2 in ops
    e = Enc()
    valvars = []
    gates = []
    isnot = []
    NB, ROWS = prob.NB, prob.ROWS
    for j in range(k):
        nwires = NB + j
        sel1 = [e.var() for _ in range(nwires)]
        sel2 = [e.var() for _ in range(nwires)]
        e.onehot(sel1)
        e.onehot(sel2)
        opv = [e.var() for _ in range(len(ops))]
        e.onehot(opv)
        o_and, o_or = opv[0], opv[1]
        o_not = opv[2] if has_not else None
        for w in range(nwires):
            for wp in range(w):
                e.add(-o_and, -sel1[w], -sel2[wp])
                e.add(-o_or, -sel1[w], -sel2[wp])
        if o_not is not None:
            if mode == "onenot":
                isnot.append(o_not)
            for w in range(nwires):
                e.add(-o_not, -sel2[w], sel1[w])
        vv = [e.var() for _ in range(ROWS)]
        for r in range(ROWS):
            svs = []
            for sel in (sel1, sel2):
                terms = []
                for w in range(nwires):
                    if w < NB:
                        if prob.wire_const(w, r) == 1:
                            terms.append(sel[w])
                    else:
                        a = e.var()
                        e.add(-a, sel[w])
                        e.add(-a, valvars[w - NB][r])
                        e.add(a, -sel[w], -valvars[w - NB][r])
                        terms.append(a)
                sv = e.var()
                e.add(-sv, *terms)
                for t in terms:
                    e.add(-t, sv)
                svs.append(sv)
            sv1, sv2 = svs
            v = vv[r]
            e.add(-o_and, -v, sv1)
            e.add(-o_and, -v, sv2)
            e.add(-o_and, v, -sv1, -sv2)
            e.add(-o_or, -v, sv1, sv2)
            e.add(-o_or, v, -sv1)
            e.add(-o_or, v, -sv2)
            if o_not is not None:
                e.add(-o_not, v, sv1)
                e.add(-o_not, -v, -sv1)
            if j == k - 1:
                e.add(v if prob.target[r] == 1 else -v)
        for w in range(nwires):
            if w < NB:
                e.add(*[vv[r] if prob.wire_const(w, r) == 0 else -vv[r]
                        for r in range(ROWS)])
            else:
                xs = []
                for r in range(ROWS):
                    x = e.var()
                    u = valvars[w - NB][r]
                    e.add(-x, vv[r], u)
                    e.add(-x, -vv[r], -u)
                    e.add(x, vv[r], -u)
                    e.add(x, -vv[r], u)
                    xs.append(x)
                e.add(*xs)
        valvars.append(vv)
        gates.append((sel1, sel2, opv))
    if mode == "onenot":
        e.onehot(isnot)   # exactly one NOT gate in the whole circuit
    return e.clauses, gates


def extract_gates(model_set, gates):
    out = []
    for (sel1, sel2, opv) in gates:
        a = next(w for w, v in enumerate(sel1) if v in model_set)
        b = next(w for w, v in enumerate(sel2) if v in model_set)
        o = next(i for i, v in enumerate(opv) if v in model_set)
        out.append((o, a, b))
    return out


def verify(prob, gates):
    """Simulate the gate list with Python ints (bitmask over rows)."""
    ROWS = prob.ROWS
    full = (1 << ROWS) - 1
    wire = []
    for w in range(prob.NB):
        wire.append(sum(prob.wire_const(w, r) << r for r in range(ROWS)))
    for (o, a, b) in gates:
        if o == 0:
            f = wire[a] & wire[b]
        elif o == 1:
            f = wire[a] | wire[b]
        else:
            f = (~wire[a]) & full
        wire.append(f)
    return wire[-1] == prob.T
