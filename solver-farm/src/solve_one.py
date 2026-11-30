"""Solver-farm worker: solve one shard of a circuit-synthesis problem.

A shard is either a chunk of cubes (from make_cubes.py) solved one by one
under assumptions, or -- with cube spec "none" -- the whole problem as a
seed/phase portfolio slice. Each cube gets a fresh CaDiCaL instance with
its own seed and a per-cube time limit enforced by a timer interrupt;
the shard stops early on the first SAT cube, or when the shard deadline
passes. With --parallel P, up to P cubes are solved concurrently in
separate processes (a GitHub standard runner has 4 vCPUs; the workflow
uses P=3 and leaves one core for the OS).

Writes a JSON result file:
  {problem, k, mode, shard, status, cubes: [{id, status, seconds}...],
   gates (when SAT), verify (when SAT), hostname, elapsed}
where status is SAT if any cube was SAT, UNSAT if every assigned cube was
proven UNSAT, else UNKNOWN (some cube timed out / never started).
"""

import argparse
import json
import os
import socket
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from encoder import make_problem, build, extract_gates, verify  # noqa: E402


def _solve_cube(job):
    """Worker entry (module-level for pickling). job is a dict."""
    from pysat.solvers import Cadical195
    clauses, gates_meta = job["clauses"], job["gates_meta"]
    prob = job["prob"]
    cube = job["cube"]
    t0 = time.time()
    s = Cadical195(bootstrap_with=clauses)
    cfg = {}
    if job.get("seed") is not None:
        cfg["seed"] = job["seed"]
    if job.get("phase") is not None:
        cfg["phase"] = job["phase"]
    if cfg:
        try:
            s.configure(cfg)
        except Exception:
            pass                      # older/newer pysat: degrade gracefully
    limit = job.get("time_limit") or 0
    res = None
    if limit > 0:
        def _interrupt():
            try:
                s.interrupt()
            except Exception:
                pass
        timer = threading.Timer(limit, _interrupt)
        timer.start()
        try:
            res = s.solve_limited(assumptions=cube, expect_interrupt=True)
        finally:
            timer.cancel()
    else:
        res = s.solve(assumptions=cube)
    dt = time.time() - t0
    if res is True:
        gates = extract_gates(set(s.get_model()), gates_meta)
        return {"id": job["cube_id"], "status": "SAT", "seconds": round(dt, 2),
                "gates": gates, "verify": verify(prob, gates)}
    if res is False:
        return {"id": job["cube_id"], "status": "UNSAT",
                "seconds": round(dt, 2)}
    return {"id": job["cube_id"], "status": "UNKNOWN",
            "seconds": round(dt, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--family", required=True,
                    choices=["census", "table", "edge"])
    ap.add_argument("--table", default=None)
    ap.add_argument("--side", type=int, default=6)
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--edges", default=None)
    ap.add_argument("--k", type=int, required=True)
    ap.add_argument("--mode", default="mono")
    ap.add_argument("--cubes-file", default=None,
                    help="cubes.json from make_cubes.py")
    ap.add_argument("--chunks-file", default=None,
                    help="chunks.json from make_cubes.py")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--seed-base", type=int, default=1000)
    ap.add_argument("--phase", type=int, default=-1,
                    help="-1 = unset (portfolio: shard parity), 0/1 = fixed")
    ap.add_argument("--time-limit", type=int, default=600,
                    help="per-cube seconds (0 = no limit)")
    ap.add_argument("--deadline", type=int, default=3300,
                    help="shard soft deadline in seconds")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--out", default="result.json")
    args = ap.parse_args()

    edges = None
    if args.edges:
        edges = [tuple(int(x) for x in pair.split("-"))
                 for pair in args.edges.split(",")]
    prob = make_problem(args.family, table=args.table, side=args.side,
                        n=args.n, edges=edges)
    clauses, gates_meta = build(prob, args.k, args.mode)

    if args.cubes_file:
        with open(args.cubes_file) as f:
            cubes = json.load(f)["cubes"]
        if args.chunks_file:
            with open(args.chunks_file) as f:
                my_ids = json.load(f)["chunks"][args.shard]
        else:
            my_ids = list(range(len(cubes)))
        my_cubes = [(cid, cubes[cid]) for cid in my_ids]
    else:
        my_cubes = [(0, [])]

    phase = args.phase if args.phase >= 0 else (
        args.shard % 2 if not args.cubes_file else None)
    jobs = []
    for cid, cube in my_cubes:
        jobs.append({"clauses": clauses, "gates_meta": gates_meta,
                     "prob": prob, "cube": cube, "cube_id": cid,
                     "seed": args.seed_base + args.shard * 100003 + cid * 7919,
                     "phase": phase, "time_limit": args.time_limit})

    result = {"problem": prob.describe(), "k": args.k, "mode": args.mode,
              "shard": args.shard, "hostname": socket.gethostname(),
              "ncubes_assigned": len(jobs), "cubes": [], "status": "UNKNOWN"}
    t0 = time.time()
    sat_hit = None
    try:
        if args.parallel > 1 and len(jobs) > 1:
            with ProcessPoolExecutor(max_workers=args.parallel) as ex:
                futs = {ex.submit(_solve_cube, j): j for j in jobs}
                pending = set(futs)
                while pending:
                    remaining = args.deadline - (time.time() - t0)
                    if remaining <= 0:
                        break
                    done, pending = wait(pending, timeout=min(30, remaining),
                                         return_when=FIRST_COMPLETED)
                    if not done:
                        continue
                    for fut in done:
                        r = fut.result()
                        result["cubes"].append(r)
                        if r["status"] == "SAT":
                            sat_hit = r
                            pending = set()
                            break
                # anything not collected counts as not-proven below
        else:
            for j in jobs:
                if time.time() - t0 > args.deadline:
                    break
                r = _solve_cube(j)
                result["cubes"].append(r)
                if r["status"] == "SAT":
                    sat_hit = r
                    break
    finally:
        done_ids = {c["id"] for c in result["cubes"]}
        for cid, _ in my_cubes:
            if cid not in done_ids:
                result["cubes"].append({"id": cid, "status": "UNKNOWN",
                                        "seconds": 0})
        result["cubes"].sort(key=lambda c: c["id"])
        if sat_hit:
            result["status"] = "SAT"
            result["gates"] = sat_hit["gates"]
            result["verify"] = sat_hit["verify"]
            result["sat_cube"] = sat_hit["id"]
        elif all(c["status"] == "UNSAT" for c in result["cubes"]):
            result["status"] = "UNSAT"
        result["elapsed"] = round(time.time() - t0, 2)
        with open(args.out, "w") as f:
            json.dump(result, f, indent=1)
    line = (f"shard {args.shard}: {result['status']} "
            f"({len(result['cubes'])} cubes, {result['elapsed']}s)")
    if sat_hit:
        line += f" gates={sat_hit['gates']} verify={sat_hit['verify']}"
    print(line, flush=True)


if __name__ == "__main__":
    main()
