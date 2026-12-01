"""Cube-and-conquer splitter for the solver farm.

Builds the encoding for (problem, k, mode) and enumerates cubes: partial
assignments over the FIRST gates' selector/op one-hot variables.

Why these variables: in any satisfying assignment, each gate's one-hot
groups (sel1, sel2, opv) contain exactly one true variable, so fixing the
true variable of each group of the first g gates picks out one branch of
the search space. Enumerating every *valid* combination of those choices
partitions the model space:

  * DISJOINT  - two different cubes disagree on some one-hot group, and a
    model satisfies exactly one choice per group, so no model lies in two
    cubes.
  * COVERING  - every model has *some* choice per group; the only
    combinations omitted are ones the encoding itself forbids:
      - and/or gates: sel1 index > sel2 index is killed by the operand
        order symmetry-breaking clauses, so only a <= b is enumerated;
      - not gates: the clauses force sel2 == sel1, so only a == b.
    Hence no model is lost: whole-problem UNSAT iff every cube is UNSAT,
    and a SAT cube yields a model of the whole problem.

Cube specs:
  g0    fix gate 0 completely (op, a, b)
  g0a   fix only gate 0's (op, a); b stays free (coarse fallback)
  g0g1  fix gates 0 and 1 completely (many cubes; use chunking)
  none  a single empty cube (pure seed/phase portfolio sharding)

Output: cubes.json (all cubes as literal lists) + chunks.json (balanced
STRIDED partition of cube indices into <= --shards groups: shard i gets
cubes[i::m], so consecutive cubes -- which share gate-0 prefixes and
tend to have correlated difficulty -- land in different shards) +
matrix.json ({"shard": [0..m-1]}) for the GitHub Actions dynamic matrix.
"""

import argparse
import itertools
import json
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from encoder import make_problem, build  # noqa: E402


def gate_choices(prob, gates_meta, j, ops):
    """All valid (op, a, b) choices for gate j, as literal lists."""
    sel1, sel2, opv = gates_meta[j]
    nwires = len(sel1)
    out = []
    for op in ops:
        if op == 2:                       # not: sel2 forced == sel1
            pairs = [(a, a) for a in range(nwires)]
        else:                             # and/or: symmetry break a <= b
            pairs = [(a, b) for a in range(nwires)
                     for b in range(a, nwires)]
        for (a, b) in pairs:
            out.append([opv[op], sel1[a], sel2[b]])
    return out


def gate_op_a_choices(gates_meta, j, ops):
    sel1, sel2, opv = gates_meta[j]
    return [[opv[op], sel1[a]] for op in ops for a in range(len(sel1))]


def enumerate_cubes(prob, gates_meta, mode, spec):
    ops = prob.allowed_ops(mode)
    if spec == "none":
        return [[]]
    if spec == "g0":
        return gate_choices(prob, gates_meta, 0, ops)
    if spec == "g0a":
        return gate_op_a_choices(gates_meta, 0, ops)
    if spec == "g0g1":
        c0 = gate_choices(prob, gates_meta, 0, ops)
        c1 = gate_choices(prob, gates_meta, 1, ops)
        return [a + b for a, b in itertools.product(c0, c1)]
    raise ValueError(f"unknown cube spec {spec!r}")


def chunk_indices(n, shards):
    """Strided partition of range(n) into m = min(shards, n) chunks:
    chunk i is cubes[i::m]. Sizes differ by at most 1, and the stride
    spreads each gate-0 prefix family across all shards (the flat cube
    list is gate-0-major, so contiguous chunks cluster difficulty)."""
    if n <= 0:
        return [[]]
    m = max(1, min(shards, n))
    return [list(range(i, n, m)) for i in range(m)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--family", required=True,
                    choices=["census", "table", "edge", "edge10"])
    ap.add_argument("--table", default=None, help="table integer (decimal)")
    ap.add_argument("--side", type=int, default=6)
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--edges", default=None,
                    help='edge list like "0-3,1-3,0-4" (edge family)')
    ap.add_argument("--aux", default="c0",
                    choices=["c0", "c1", "x0", "nx0", "or02"],
                    help="edge10 only: fixed column of the aux wire")
    ap.add_argument("--consts", default="on", choices=["on", "off"],
                    help="table only: off drops the const0/const1 wires")
    ap.add_argument("--k", type=int, required=True)
    ap.add_argument("--mode", default="mono")
    ap.add_argument("--cube-spec", default="g0",
                    choices=["g0", "g0a", "g0g1", "none"])
    ap.add_argument("--shards", type=int, default=32)
    ap.add_argument("--out-prefix", default=".")
    args = ap.parse_args()

    edges = None
    if args.edges:
        edges = [tuple(int(x) for x in pair.split("-"))
                 for pair in args.edges.split(",")]
    prob = make_problem(args.family, table=args.table, side=args.side,
                        n=args.n, edges=edges, aux=args.aux,
                        consts=(args.consts == "on"))
    clauses, gates_meta = build(prob, args.k, args.mode)
    cubes = enumerate_cubes(prob, gates_meta, args.mode, args.cube_spec)
    chunks = chunk_indices(len(cubes), args.shards)

    meta = {"problem": prob.describe(), "k": args.k, "mode": args.mode,
            "cube_spec": args.cube_spec,
            "nvars": max((abs(l) for c in clauses for l in c), default=0),
            "nclauses": len(clauses), "ncubes": len(cubes)}
    with open(f"{args.out_prefix}/cubes.json", "w") as f:
        json.dump({"meta": meta, "cubes": cubes}, f)
    with open(f"{args.out_prefix}/chunks.json", "w") as f:
        json.dump({"chunks": chunks}, f)
    matrix = {"shard": list(range(len(chunks)))}
    with open(f"{args.out_prefix}/matrix.json", "w") as f:
        json.dump(matrix, f)
    print(f"problem={meta['problem']} k={args.k} mode={args.mode} "
          f"spec={args.cube_spec} cubes={len(cubes)} "
          f"shards={len(chunks)} clauses={len(clauses)}")
    # single-line JSON for $GITHUB_OUTPUT consumption
    print("matrix=" + json.dumps(matrix))


if __name__ == "__main__":
    main()
