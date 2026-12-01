"""Solver-farm worker: solve one shard of a circuit-synthesis problem.

A shard is either a chunk of cubes (from make_cubes.py) solved one by one
under assumptions, or -- with cube spec "none" -- the whole problem as a
seed/phase portfolio slice. With --parallel P, up to P cubes are solved
concurrently, each in its OWN subprocess (own process group).

Time limits are enforced by the OS, not by the solver: the parent watches
each cube process and SIGKILLs its process group when the per-cube limit
(or the shard deadline) expires. This replaces the v1 design, where a
threading.Timer -> Cadical.interrupt() inside the worker was supposed to
stop the solve: in the first farm run (pequalnp-bootc run 46330904465)
the interrupts never stopped the solves, the parent then blocked on
ProcessPoolExecutor shutdown, no shard ever wrote a result file, and all
20 shards were cancelled at the job timeout with zero coverage reported.

The result JSON is rewritten INCREMENTALLY (atomically, via temp file +
os.replace) after every cube finishes or times out, so a shard that is
killed or hits its deadline still leaves a valid partial result for the
upload step: completed cubes keep their verdicts, the rest read UNKNOWN.

Writes a JSON result file:
  {problem, k, mode, shard, status, cubes: [{id, status, seconds}...],
   ncubes_assigned, ncubes_total (cubes in the whole run, so aggregate.py
   can certify coverage), gates (when SAT), verify (when SAT), hostname,
   elapsed}
where status is SAT if any cube was SAT, UNSAT if every assigned cube was
proven UNSAT, else UNKNOWN (some cube timed out / never started).
"""

import argparse
import json
import multiprocessing as mp
import os
import signal
import socket
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from encoder import make_problem, build, extract_gates, verify  # noqa: E402

# Heavy read-only data shared with cube workers. With the fork start
# method the children inherit these globals, so the (large) clause list
# is never pickled per cube.
_CTX = {}

_STOP = False


def _on_signal(signum, frame):
    global _STOP
    _STOP = True


def _cube_child(cube_id, cube, seed, phase, conn):
    """Worker entry: solve one cube, send the result dict, exit.

    No timers, no interrupts: the parent enforces the time limit by
    killing this process's group. Plain solve() only.
    """
    try:
        os.setsid()               # own process group: parent kills by pgid
    except Exception:
        pass
    from pysat.solvers import Cadical195
    clauses, gates_meta, prob = _CTX["clauses"], _CTX["gates_meta"], _CTX["prob"]
    t0 = time.time()
    try:
        s = Cadical195(bootstrap_with=clauses)
        cfg = {}
        if seed is not None:
            cfg["seed"] = seed
        if phase is not None:
            cfg["phase"] = phase
        if cfg:
            try:
                s.configure(cfg)
            except Exception:
                pass              # older/newer pysat: degrade gracefully
        res = s.solve(assumptions=cube)
        dt = time.time() - t0
        if res is True:
            gates = extract_gates(set(s.get_model()), gates_meta)
            out = {"id": cube_id, "status": "SAT", "seconds": round(dt, 2),
                   "gates": gates, "verify": verify(prob, gates)}
        elif res is False:
            out = {"id": cube_id, "status": "UNSAT", "seconds": round(dt, 2)}
        else:
            out = {"id": cube_id, "status": "UNKNOWN",
                   "seconds": round(dt, 2)}
    except Exception as e:        # report and let the parent move on
        out = {"id": cube_id, "status": "UNKNOWN",
               "seconds": round(time.time() - t0, 2),
               "error": f"{type(e).__name__}: {e}"}
    try:
        conn.send(out)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _kill_group(proc):
    """SIGKILL a cube worker's whole process group; fall back to the
    process itself. Never raises."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--family", required=True,
                    choices=["census", "table", "edge", "edge10"])
    ap.add_argument("--table", default=None)
    ap.add_argument("--side", type=int, default=6)
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--edges", default=None)
    ap.add_argument("--aux", default="c0",
                    choices=["c0", "c1", "x0", "nx0", "or02"],
                    help="edge10 only: fixed column of the aux wire")
    ap.add_argument("--consts", default="on", choices=["on", "off"],
                    help="table only: off drops the const0/const1 wires")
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
                    help="per-cube seconds, OS-enforced (0 = no limit)")
    ap.add_argument("--deadline", type=int, default=3300,
                    help="shard soft deadline in seconds (0 = none)")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--out", default="result.json")
    args = ap.parse_args()

    edges = None
    if args.edges:
        edges = [tuple(int(x) for x in pair.split("-"))
                 for pair in args.edges.split(",")]
    prob = make_problem(args.family, table=args.table, side=args.side,
                        n=args.n, edges=edges, aux=args.aux,
                        consts=(args.consts == "on"))
    clauses, gates_meta = build(prob, args.k, args.mode)
    _CTX.update(clauses=clauses, gates_meta=gates_meta, prob=prob)

    ncubes_total = 1
    if args.cubes_file:
        with open(args.cubes_file) as f:
            cubes = json.load(f)["cubes"]
        ncubes_total = len(cubes)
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
    jobs = [{"cube_id": cid, "cube": cube,
             "seed": args.seed_base + args.shard * 100003 + cid * 7919,
             "phase": phase} for cid, cube in my_cubes]

    result = {"problem": prob.describe(), "k": args.k, "mode": args.mode,
              "shard": args.shard, "hostname": socket.gethostname(),
              "ncubes_assigned": len(jobs), "ncubes_total": ncubes_total,
              "cubes": [], "status": "UNKNOWN"}
    by_id = {cid: {"id": cid, "status": "UNKNOWN", "seconds": 0}
             for cid, _ in my_cubes}
    t0 = time.time()
    sat_hit = None

    def flush():
        result["cubes"] = [by_id[cid] for cid, _ in my_cubes]
        if sat_hit:
            result["status"] = "SAT"
            result["gates"] = sat_hit["gates"]
            result["verify"] = sat_hit["verify"]
            result["sat_cube"] = sat_hit["id"]
        elif by_id and all(c["status"] == "UNSAT" for c in by_id.values()):
            result["status"] = "UNSAT"
        else:
            result["status"] = "UNKNOWN"
        result["elapsed"] = round(time.time() - t0, 2)
        tmp = args.out + ".tmp"
        with open(tmp, "w") as f:
            json.dump(result, f, indent=1)
        os.replace(tmp, args.out)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    ctx = mp.get_context("fork")
    max_par = max(1, args.parallel)
    queue = list(jobs)
    inflight = {}                 # pid -> {proc, conn, job, t0, limit}

    def launch(job):
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_cube_child,
                           args=(job["cube_id"], job["cube"],
                                 job["seed"], job["phase"], child_conn))
        proc.start()
        child_conn.close()        # parent keeps only the receive end
        limits = []
        if args.time_limit > 0:
            limits.append(args.time_limit)
        if args.deadline > 0:
            limits.append(max(0.0, args.deadline - (time.time() - t0)))
        inflight[proc.pid] = {"proc": proc, "conn": parent_conn,
                              "job": job, "t0": time.time(),
                              "limit": min(limits) if limits else None}

    def reap(pid, entry, cube_result):
        by_id[entry["job"]["cube_id"]] = cube_result
        try:
            entry["conn"].close()
        except Exception:
            pass
        entry["proc"].join(timeout=2)
        if entry["proc"].is_alive():
            _kill_group(entry["proc"])
            entry["proc"].join(timeout=2)
        del inflight[pid]
        flush()

    flush()                       # valid partial result from the start
    while queue or inflight:
        if _STOP or sat_hit:
            break
        if args.deadline > 0 and time.time() - t0 > args.deadline:
            break
        while queue and len(inflight) < max_par and not _STOP:
            if args.deadline > 0 and time.time() - t0 > args.deadline:
                break
            launch(queue.pop(0))
        if not inflight:
            break
        progressed = False
        for pid, entry in list(inflight.items()):
            conn = entry["conn"]
            if conn.poll():
                try:
                    r = conn.recv()
                except EOFError:
                    r = {"id": entry["job"]["cube_id"], "status": "UNKNOWN",
                         "seconds": round(time.time() - entry["t0"], 2),
                         "error": "worker exited without a result"}
                reap(pid, entry, r)
                progressed = True
                if r["status"] == "SAT":
                    sat_hit = r
                    break
            elif (entry["limit"] is not None
                    and time.time() - entry["t0"] > entry["limit"]):
                _kill_group(entry["proc"])
                reap(pid, entry,
                     {"id": entry["job"]["cube_id"], "status": "UNKNOWN",
                      "seconds": round(time.time() - entry["t0"], 2),
                      "timeout": True})
                progressed = True
            elif not entry["proc"].is_alive():
                # died without sending (e.g. OOM-killed): collect as UNKNOWN
                try:
                    r = conn.recv() if conn.poll() else {
                        "id": entry["job"]["cube_id"], "status": "UNKNOWN",
                        "seconds": round(time.time() - entry["t0"], 2),
                        "error": "worker died"}
                except EOFError:
                    r = {"id": entry["job"]["cube_id"], "status": "UNKNOWN",
                         "seconds": round(time.time() - entry["t0"], 2),
                         "error": "worker died"}
                reap(pid, entry, r)
                progressed = True
        if not progressed:
            time.sleep(0.05)

    # stop everything still running (SAT found / deadline / signal) and
    # record those cubes as timed out, so the final file shows real
    # elapsed times instead of the initial UNKNOWN/0 placeholders
    for pid, entry in list(inflight.items()):
        cid = entry["job"]["cube_id"]
        stopped = {"id": cid, "status": "UNKNOWN",
                   "seconds": round(time.time() - entry["t0"], 2)}
        if not sat_hit:
            stopped["timeout"] = True
        by_id[cid] = stopped
        _kill_group(entry["proc"])
        entry["proc"].join(timeout=2)
        try:
            entry["conn"].close()
        except Exception:
            pass
    inflight.clear()
    flush()

    line = (f"shard {args.shard}: {result['status']} "
            f"({len(result['cubes'])} cubes, {result['elapsed']}s)")
    if sat_hit:
        line += f" gates={sat_hit['gates']} verify={sat_hit['verify']}"
    print(line, flush=True)


if __name__ == "__main__":
    main()
