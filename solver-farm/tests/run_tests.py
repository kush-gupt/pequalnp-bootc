"""Local test suite for the solver farm.

Run with a python that has python-sat installed:

    .venv/bin/python tests/run_tests.py

Covers:
  1. cube counts for the three families / specs
  2. known SAT/UNSAT instances (whole-problem, via the solve_one CLI)
  3. cube coverage: all cubes UNSAT at k=2, a SAT cube at k=3 whose
     gates re-verify by simulation
  4. CLI end-to-end: make_cubes -> solve_one (per shard) -> aggregate
  5. FORCED-TIMEOUT regression (v2): a hard census cube with a tiny
     per-cube limit must be killed by the OS-level timeout, the shard
     must exit on its own in ~the limit (not hang to the deadline),
     and the result file must exist with the cube marked UNKNOWN/timeout.
     Also: the result file must exist and be valid JSON *while* a hard
     cube is still running (incremental writes), a SIGTERM mid-solve
     must still leave a valid file, and the shard deadline must cut a
     long cube the same way.
  6. edge10 family: for every aux mode the encoder target and the aux
     wire's fixed column match a brute-force evaluator; k=2 SAT /
     k=1 UNSAT end-to-end on a 3-vertex path graph.
  7. table consts=off: NB drops to n and satisfiability agrees with
     consts=on at k where a constant-free hand circuit exists (and at
     the k below it).
  8. strided chunking: chunks partition the cube set exactly and sizes
     differ by at most 1.
  9. aggregate hardening: complete all-UNSAT coverage -> UNSAT; a
     missing shard -> UNKNOWN with the exact missing count; a cube
     left UNKNOWN by its shard -> UNKNOWN; any SAT shard -> SAT; the
     seconds histogram is emitted.

Exits 0 iff every check passes.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)
PY = sys.executable

FAILURES = []


def check(name, cond, extra=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name} {extra}")
    if not cond:
        FAILURES.append(name)


def run_cli(args, timeout=300):
    t0 = time.time()
    p = subprocess.run([PY] + args, capture_output=True, text=True,
                       timeout=timeout)
    return p, time.time() - t0


# the (x0&x1)|(x2&x3) table over inputs x0..x3 (bits 0..3 of the row)
F_TABLE = sum((((r & 1) & ((r >> 1) & 1)) | (((r >> 2) & 1) & ((r >> 3) & 1)))
              << r for r in range(16))
TRI_EDGES = "0-1,1-2,0-2"
EDGES8 = ",".join(f"{i}-{(i + 1) % 8}" for i in range(8)) + ",0-4,1-5"


def test_cube_counts():
    from encoder import make_problem, build
    from make_cubes import enumerate_cubes
    cases = [
        ("census g0=156", dict(family="census", table="1885488332", side=6),
         15, "mono", "g0", 156),
        ("census g0a=24", dict(family="census", table="1885488332", side=6),
         15, "mono", "g0a", 24),
        ("table mono=72", dict(family="table", table=str(F_TABLE), n=6),
         6, "mono", "g0", 72),
        ("table gen=80", dict(family="table", table=str(F_TABLE), n=6),
         6, "gen", "g0", 80),
        ("edge mono=110", dict(family="edge", n=8,
                               edges=[tuple(int(x) for x in p.split("-"))
                                      for p in EDGES8.split(",")]),
         6, "mono", "g0", 110),
        ("edge onenot=120", dict(family="edge", n=8,
                                 edges=[tuple(int(x) for x in p.split("-"))
                                        for p in EDGES8.split(",")]),
         6, "onenot", "g0", 120),
        ("edge gen=120", dict(family="edge", n=8,
                              edges=[tuple(int(x) for x in p.split("-"))
                                     for p in EDGES8.split(",")]),
         6, "gen", "g0", 120),
    ]
    for name, kw, k, mode, spec, want in cases:
        prob = make_problem(**kw)
        _, meta = build(prob, k, mode)
        got = len(enumerate_cubes(prob, meta, mode, spec))
        check(f"cube count {name}", got == want, f"(got {got})")


def solve_whole(family_args, k, mode, limit=120):
    """Whole-problem solve through the solve_one CLI (no cubes file)."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "r.json")
        p, _ = run_cli([os.path.join(SRC, "solve_one.py"),
                        "--family", family_args[0]] + family_args[1] +
                       ["--k", str(k), "--mode", mode,
                        "--time-limit", "100", "--deadline", "110",
                        "--out", out], timeout=limit)
        res = json.load(open(out))
        return res


def test_known_instances():
    r = solve_whole(("table", ["--table", str(F_TABLE), "--n", "4"]),
                    3, "mono")
    check("table f k=3 SAT", r["status"] == "SAT" and r["verify"] is True,
          f"({r['status']})")
    r = solve_whole(("table", ["--table", str(F_TABLE), "--n", "4"]),
                    2, "mono")
    check("table f k=2 UNSAT", r["status"] == "UNSAT", f"({r['status']})")
    r = solve_whole(("edge", ["--edges", TRI_EDGES, "--n", "3"]),
                    5, "mono")
    check("triangle k=5 SAT", r["status"] == "SAT" and r["verify"] is True,
          f"({r['status']})")
    r = solve_whole(("edge", ["--edges", TRI_EDGES, "--n", "3"]),
                    2, "mono")
    check("triangle k=2 UNSAT", r["status"] == "UNSAT", f"({r['status']})")
    r = solve_whole(("edge", ["--edges", TRI_EDGES, "--n", "3"]),
                    5, "gen")
    check("triangle k=5 gen SAT", r["status"] == "SAT" and r["verify"] is True,
          f"({r['status']})")
    r = solve_whole(("edge", ["--edges", TRI_EDGES, "--n", "3"]),
                    2, "gen")
    check("triangle k=2 gen UNSAT", r["status"] == "UNSAT", f"({r['status']})")
    r = solve_whole(("edge", ["--edges", "0-1", "--n", "2"]),
                    1, "gen")
    check("single edge k=1 gen SAT", r["status"] == "SAT" and r["verify"] is True,
          f"({r['status']})")


def test_edge_gen_encoding():
    """gen differs from onenot only by the exactly-one-NOT onehot at the
    end: for k gates that is 1 + k*(k-1)/2 extra clauses in onenot, and
    the variable counts are identical."""
    from encoder import make_problem, build
    petersen = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 0), (0, 5), (1, 6),
                (2, 7), (3, 8), (4, 9), (5, 7), (7, 9), (9, 6), (6, 8),
                (8, 5)]
    prob = make_problem("edge", n=11, edges=petersen)
    for k in (6, 18):
        cg, _ = build(prob, k, "gen")
        co, _ = build(prob, k, "onenot")
        want = 1 + k * (k - 1) // 2
        check(f"edge gen vs onenot clauses k={k}",
              len(co) - len(cg) == want,
              f"(gen={len(cg)} onenot={len(co)} want_diff={want})")


def test_coverage():
    from encoder import make_problem, build, extract_gates, verify
    from make_cubes import enumerate_cubes
    from pysat.solvers import Cadical195
    prob = make_problem("table", table=str(F_TABLE), n=4)
    clauses, meta = build(prob, 2, "mono")
    cubes = enumerate_cubes(prob, meta, "mono", "g0")
    all_unsat = True
    for c in cubes:
        s = Cadical195(bootstrap_with=clauses)
        if s.solve(assumptions=c) is not False:
            all_unsat = False
        s.delete()
    check("coverage k=2: all 42 cubes UNSAT",
          len(cubes) == 42 and all_unsat, f"(cubes={len(cubes)})")
    clauses, meta = build(prob, 3, "mono")
    cubes = enumerate_cubes(prob, meta, "mono", "g0")
    sat_gates = None
    for c in cubes:
        s = Cadical195(bootstrap_with=clauses)
        if s.solve(assumptions=c) is True:
            sat_gates = extract_gates(set(s.get_model()), meta)
        s.delete()
        if sat_gates:
            break
    check("coverage k=3: a cube is SAT and gates verify",
          sat_gates is not None and verify(prob, sat_gates),
          f"(gates={sat_gates})")


def test_cli_end_to_end():
    with tempfile.TemporaryDirectory() as d:
        for k, want in ((3, "SAT"), (2, "UNSAT")):
            sub = os.path.join(d, f"k{k}")
            os.makedirs(sub)
            p, _ = run_cli([os.path.join(SRC, "make_cubes.py"),
                            "--family", "table", "--table", str(F_TABLE),
                            "--n", "4", "--k", str(k), "--mode", "mono",
                            "--cube-spec", "g0", "--shards", "2",
                            "--out-prefix", sub])
            assert p.returncode == 0, p.stderr
            # mirror the workflow: shard results land in their OWN dir
            # (aggregate.py reads every *.json under the dir it is given)
            resdir = os.path.join(sub, "results")
            os.makedirs(resdir)
            for shard in (0, 1):
                p, _ = run_cli([os.path.join(SRC, "solve_one.py"),
                                "--family", "table", "--table", str(F_TABLE),
                                "--n", "4", "--k", str(k), "--mode", "mono",
                                "--cubes-file", f"{sub}/cubes.json",
                                "--chunks-file", f"{sub}/chunks.json",
                                "--shard", str(shard),
                                "--time-limit", "60", "--deadline", "120",
                                "--parallel", "3",
                                "--out", f"{resdir}/result-{shard}.json"])
                assert p.returncode == 0, p.stderr
            p, _ = run_cli([os.path.join(SRC, "aggregate.py"), resdir])
            check(f"CLI end-to-end k={k} verdict {want}",
                  f"Verdict: {want}" in p.stdout)


def _census_hard_chunks(d, shard_cubes):
    """cubes.json for census k=15 (156 g0 cubes) + a chunks file whose
    shard 0 is `shard_cubes`. Cubes 1.. are hard: each ran >15 s in
    probing (the k=15 instance is the open L-meta-80900 question)."""
    p, _ = run_cli([os.path.join(SRC, "make_cubes.py"),
                    "--family", "census", "--table", "1885488332",
                    "--side", "6", "--k", "15", "--mode", "mono",
                    "--cube-spec", "g0", "--shards", "156",
                    "--out-prefix", d])
    assert p.returncode == 0, p.stderr
    chunks = [list(shard_cubes)] + [[] for _ in range(155)]
    with open(os.path.join(d, "chunks-hard.json"), "w") as f:
        json.dump({"chunks": chunks}, f)


def _solve_hard(d, extra_args, backstop=90):
    out = os.path.join(d, "result.json")
    t0 = time.time()
    try:
        p = subprocess.run(
            [PY, os.path.join(SRC, "solve_one.py"),
             "--family", "census", "--table", "1885488332", "--side", "6",
             "--k", "15", "--mode", "mono",
             "--cubes-file", os.path.join(d, "cubes.json"),
             "--chunks-file", os.path.join(d, "chunks-hard.json"),
             "--shard", "0", "--out", out] + extra_args,
            capture_output=True, text=True, timeout=backstop)
        wall = time.time() - t0
        return p, wall, out
    except subprocess.TimeoutExpired:
        return None, time.time() - t0, out


def test_forced_timeout():
    limit = 5
    with tempfile.TemporaryDirectory() as d:
        _census_hard_chunks(d, [1])
        p, wall, out = _solve_hard(
            d, ["--time-limit", str(limit), "--deadline", "600",
                "--parallel", "1"])
        check("timeout: shard exits on its own (no hang)",
              p is not None, f"(wall={wall:.1f}s)")
        if p is None:
            return
        check("timeout: wall within ~2x the limit",
              wall <= 2 * limit + 10, f"(wall={wall:.1f}s, limit={limit}s)")
        ok = os.path.exists(out)
        res = json.load(open(out)) if ok else {}
        cube = (res.get("cubes") or [{}])[0]
        check("timeout: result file marks cube UNKNOWN/timeout",
              ok and res.get("status") == "UNKNOWN"
              and cube.get("status") == "UNKNOWN"
              and cube.get("timeout") is True,
              f"({cube})")
    # parallel scheduler: 3 hard cubes at once, same limit
    with tempfile.TemporaryDirectory() as d:
        _census_hard_chunks(d, [1, 2, 3])
        p, wall, out = _solve_hard(
            d, ["--time-limit", str(limit), "--deadline", "600",
                "--parallel", "3"])
        res = json.load(open(out)) if os.path.exists(out) else {}
        cubes = res.get("cubes") or []
        check("timeout (parallel 3): wall within ~2x the limit, "
              "all cubes UNKNOWN/timeout",
              p is not None and wall <= 2 * limit + 10
              and len(cubes) == 3
              and all(c.get("timeout") is True for c in cubes),
              f"(wall={wall:.1f}s, cubes={cubes})")
    # shard deadline cuts a long cube the same way
    with tempfile.TemporaryDirectory() as d:
        _census_hard_chunks(d, [1])
        p, wall, out = _solve_hard(
            d, ["--time-limit", "600", "--deadline", "8",
                "--parallel", "1"])
        res = json.load(open(out)) if os.path.exists(out) else {}
        cube = (res.get("cubes") or [{}])[0]
        check("deadline: shard stops at the deadline with UNKNOWN/timeout",
              p is not None and wall <= 2 * 8 + 10
              and cube.get("timeout") is True,
              f"(wall={wall:.1f}s, cube={cube})")


def test_incremental_and_signal():
    with tempfile.TemporaryDirectory() as d:
        _census_hard_chunks(d, [1])
        out = os.path.join(d, "result.json")
        proc = subprocess.Popen(
            [PY, os.path.join(SRC, "solve_one.py"),
             "--family", "census", "--table", "1885488332", "--side", "6",
             "--k", "15", "--mode", "mono",
             "--cubes-file", os.path.join(d, "cubes.json"),
             "--chunks-file", os.path.join(d, "chunks-hard.json"),
             "--shard", "0", "--time-limit", "300", "--deadline", "600",
             "--parallel", "1", "--out", out],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            valid_early = False
            t0 = time.time()
            while time.time() - t0 < 15:
                if os.path.exists(out):
                    try:
                        r = json.load(open(out))
                        valid_early = (r["cubes"][0]["status"] == "UNKNOWN")
                        break
                    except Exception:
                        pass
                time.sleep(0.25)
            check("incremental: valid result file while cube still running",
                  valid_early)
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=30)
            r = json.load(open(out))
            check("signal: SIGTERM leaves a valid flushed result",
                  rc is not None and r["status"] == "UNKNOWN")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_edge10():
    from encoder import make_problem, build, extract_gates, verify
    from pysat.solvers import Cadical195
    path_edges = [(0, 1), (1, 2)]

    def brute_target(r, edges):
        return 1 if any(((r >> u) & 1) and ((r >> v) & 1)
                        for (u, v) in edges) else 0

    aux_want = {"c0": lambda r: 0, "c1": lambda r: 1,
                "x0": lambda r: r & 1, "nx0": lambda r: 1 - (r & 1),
                "or02": lambda r: (r & 1) | ((r >> 2) & 1)}
    ok = True
    for aux, fn in aux_want.items():
        p = make_problem("edge10", n=3, edges=path_edges, aux=aux)
        ok &= (p.NB == 4 and p.ROWS == 8
               and all(p.target[r] == brute_target(r, path_edges)
                       for r in range(8))
               and all(p.wire_const(3, r) == fn(r) for r in range(8))
               and all(p.wire_const(w, r) == ((r >> w) & 1)
                       for w in range(3) for r in range(8)))
    check("edge10: target + aux column match brute force (5 modes)", ok)

    petersen = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 0), (0, 5), (1, 6),
                (2, 7), (3, 8), (4, 9), (5, 7), (7, 9), (9, 6), (6, 8),
                (8, 5)]
    p = make_problem("edge10", n=10, edges=petersen, aux="nx0")
    check("edge10: Petersen shape NB=11 ROWS=1024, target brute-forced",
          p.NB == 11 and p.ROWS == 1024
          and all(p.target[r] == brute_target(r, petersen)
                  for r in range(1024)))

    p = make_problem("edge10", n=3, edges=path_edges, aux="nx0")
    sat_ok = unsat_ok = False
    clauses, meta = build(p, 2, "mono")
    s = Cadical195(bootstrap_with=clauses)
    if s.solve() is True:
        sat_ok = verify(p, extract_gates(set(s.get_model()), meta))
    s.delete()
    clauses, _ = build(p, 1, "mono")
    s = Cadical195(bootstrap_with=clauses)
    unsat_ok = s.solve() is False
    s.delete()
    check("edge10: path graph k=2 SAT (verified), k=1 UNSAT",
          sat_ok and unsat_ok)

    rejected = False
    try:
        make_problem("edge10", n=2, edges=[(0, 1)], aux="or02")
    except ValueError:
        rejected = True
    check("edge10: aux or02 with n=2 rejected", rejected)


def test_table_consts():
    from encoder import make_problem, build, extract_gates, verify
    from pysat.solvers import Cadical195

    def solve(prob, k):
        clauses, meta = build(prob, k, "mono")
        s = Cadical195(bootstrap_with=clauses)
        res = s.solve()
        gates = (extract_gates(set(s.get_model()), meta)
                 if res is True else None)
        s.delete()
        return res, gates

    p_on = make_problem("table", table=str(F_TABLE), n=4)
    p_off = make_problem("table", table=str(F_TABLE), n=4, consts=False)
    check("table consts: NB is n+2 on, n off",
          p_on.NB == 6 and p_off.NB == 4,
          f"(on={p_on.NB} off={p_off.NB})")
    # F = (x0&x1)|(x2&x3) has a 3-gate constant-free circuit, none with 2
    r_on, g_on = solve(p_on, 3)
    r_off, g_off = solve(p_off, 3)
    check("table consts: k=3 SAT both ways, gates verify",
          r_on is True and r_off is True
          and verify(p_on, g_on) and verify(p_off, g_off),
          f"(on={r_on} off={r_off})")
    r_on, _ = solve(p_on, 2)
    r_off, _ = solve(p_off, 2)
    check("table consts: k=2 UNSAT both ways",
          r_on is False and r_off is False)


def test_chunking_strided():
    from make_cubes import chunk_indices
    ok = True
    detail = ""
    for (n, shards) in [(10, 3), (7, 7), (5, 32), (43, 20), (1, 4),
                        (100, 256), (0, 8)]:
        chunks = chunk_indices(n, shards)
        flat = [i for c in chunks for i in c]
        sizes = [len(c) for c in chunks]
        good = (sorted(flat) == list(range(n))
                and (not sizes or max(sizes) - min(sizes) <= 1)
                and all(c == list(range(i, n, len(chunks)))
                        for i, c in enumerate(chunks) if n > 0))
        if not good:
            ok = False
            detail = f"(n={n} shards={shards} chunks={chunks})"
    check("strided chunking: exact partition, sizes within 1, "
          "chunk i == cubes[i::m]", ok, detail)


def _write_result(d, shard, cube_specs, total, status=None):
    """cube_specs: list of (cube_id, cube_status, seconds)."""
    cubes = [{"id": cid, "status": st, "seconds": sec}
             for (cid, st, sec) in cube_specs]
    if status is None:
        status = ("SAT" if any(st == "SAT" for _, st, _ in cube_specs)
                  else "UNSAT" if all(st == "UNSAT"
                                      for _, st, _ in cube_specs)
                  else "UNKNOWN")
    r = {"problem": {"family": "table", "n": 4}, "k": 2, "mode": "mono",
         "shard": shard, "status": status, "hostname": "test",
         "elapsed": 1.0, "ncubes_total": total, "cubes": cubes}
    if status == "SAT":
        r["gates"] = [(0, 0, 1)]
        r["verify"] = True
        r["sat_cube"] = cube_specs[0][0]
    with open(os.path.join(d, f"result-{shard}.json"), "w") as f:
        json.dump(r, f)


def test_aggregate_hardening():
    cases = []

    def run_case(name, writer, want_verdict, extra_needles=()):
        with tempfile.TemporaryDirectory() as d:
            writer(d)
            p, _ = run_cli([os.path.join(SRC, "aggregate.py"), d])
            ok = f"Verdict: {want_verdict}" in p.stdout and all(
                x in p.stdout for x in extra_needles)
            cases.append((name, ok, p.stdout))

    run_case("complete UNSAT",
             lambda d: (_write_result(d, 0, [(0, "UNSAT", 0.05),
                                             (1, "UNSAT", 2.5)], 4),
                        _write_result(d, 1, [(2, "UNSAT", 30.0),
                                             (3, "UNSAT", 400.0)], 4)),
             "UNSAT", ("histogram", ">=300s: 1"))
    run_case("missing shard",
             lambda d: _write_result(d, 0, [(0, "UNSAT", 0.05),
                                            (1, "UNSAT", 2.5)], 4),
             "UNKNOWN", ("missing 2",))
    run_case("cube left UNKNOWN",
             lambda d: (_write_result(d, 0, [(0, "UNSAT", 0.05),
                                             (1, "UNSAT", 2.5)], 4),
                        _write_result(d, 1, [(2, "UNSAT", 30.0),
                                             (3, "UNKNOWN", 5.0)], 4)),
             "UNKNOWN", ("missing 0",))
    run_case("any SAT",
             lambda d: (_write_result(d, 0, [(0, "UNSAT", 0.05),
                                             (1, "UNSAT", 2.5)], 4),
                        _write_result(d, 1, [(2, "SAT", 1.0)], 4,
                                      status="SAT")),
             "SAT")

    def stray_files(d):
        _write_result(d, 0, [(0, "UNSAT", 0.05), (1, "UNSAT", 2.5)], 4)
        _write_result(d, 1, [(2, "UNSAT", 30.0), (3, "UNSAT", 400.0)], 4)
        # run-metadata files sharing the results dir must be skipped,
        # not crash the aggregator (cubes.json doubles as meta source)
        with open(os.path.join(d, "cubes.json"), "w") as f:
            json.dump({"meta": {"ncubes": 4}, "cubes": [[], [], [], []]}, f)
        with open(os.path.join(d, "chunks.json"), "w") as f:
            json.dump({"chunks": [[0, 1], [2, 3]]}, f)
        with open(os.path.join(d, "matrix.json"), "w") as f:
            json.dump({"shard": [0, 1]}, f)

    run_case("stray metadata files skipped", stray_files, "UNSAT")
    for name, ok, out in cases:
        check(f"aggregate hardening: {name}", ok,
              "" if ok else f"\n{out}")


def main():
    test_cube_counts()
    test_known_instances()
    test_edge_gen_encoding()
    test_coverage()
    test_cli_end_to_end()
    test_forced_timeout()
    test_incremental_and_signal()
    test_edge10()
    test_table_consts()
    test_chunking_strided()
    test_aggregate_hardening()
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILURE(S): {FAILURES}")
        return 1
    print("\nALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
