"""Aggregate solver-farm shard results into one verdict.

Reads every result JSON under a directory (the downloaded artifacts) and
prints a summary. Verdict logic:
  SAT     - any shard found a SAT cube (gate list printed, with its
            independent simulation check)
  UNSAT   - the cube coverage is COMPLETE and every reported cube is
            UNSAT: the number of distinct reported cube ids equals the
            run's total cube count (meta ncubes). The total is taken
            from, in priority order: an explicit cubes.json path
            (argv[2]), a cubes.json inside the results directory, or
            the ncubes_total field solve_one embeds in every result.
            If the total is unknown, or any cube is missing / not
            UNSAT / reported with conflicting statuses, the verdict is
            never UNSAT.
  UNKNOWN - anything else (timeouts, missing shards, partial coverage),
            with the exact missing-cube count when the total is known.
Also emits a per-cube solve-seconds histogram (the data needed to set
cube_minutes empirically).
Exit code 0 always; the verdict is in the output / step summary.
"""

import glob
import json
import os
import sys

HIST_EDGES = [0.1, 1, 10, 60, 300]
HIST_LABELS = ["<0.1s", "0.1-1s", "1-10s", "10-60s", "60-300s", ">=300s"]


def seconds_histogram(seconds):
    counts = [0] * len(HIST_LABELS)
    for s in seconds:
        for i, edge in enumerate(HIST_EDGES):
            if s < edge:
                counts[i] += 1
                break
        else:
            counts[-1] += 1
    return " | ".join(f"{lab}: {c}" for lab, c in zip(HIST_LABELS, counts))


def load_meta_ncubes(path):
    try:
        with open(path) as fh:
            return json.load(fh)["meta"]["ncubes"]
    except Exception as e:
        print(f"warning: could not read meta from {path}: {e}")
        return None


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "results"
    files = sorted(glob.glob(os.path.join(d, "**", "*.json"), recursive=True))
    results = []
    for f in files:
        try:
            with open(f) as fh:
                r = json.load(fh)
        except Exception as e:
            print(f"warning: could not read {f}: {e}")
            continue
        # skip run-metadata / stray JSON (cubes.json, chunks.json,
        # matrix.json, ...): a shard result always carries an integer
        # shard id and a cubes list
        if not (isinstance(r, dict) and isinstance(r.get("shard"), int)
                and isinstance(r.get("cubes"), list)):
            print(f"note: skipping non-result file {f}")
            continue
        results.append(r)
    if not results:
        print("No shard results found.")
        return
    head = results[0]
    print(f"Problem: {head['problem']}  k={head['k']}  mode={head['mode']}")
    print(f"Shards reporting: {len(results)}")

    # run total: explicit cubes.json > cubes.json in dir > embedded field
    total = None
    if len(sys.argv) > 2:
        total = load_meta_ncubes(sys.argv[2])
    if total is None and os.path.exists(os.path.join(d, "cubes.json")):
        total = load_meta_ncubes(os.path.join(d, "cubes.json"))
    if total is None:
        embedded = [r["ncubes_total"] for r in results
                    if isinstance(r.get("ncubes_total"), int)]
        if embedded:
            total = max(embedded)

    # per-cube view across all shards, keyed by cube id
    per_cube = {}
    conflicts = 0
    sat = None
    for r in results:
        cubes = r.get("cubes", [])
        print(f"  shard {r['shard']:>3}: {r['status']:<7} "
              f"cubes={len(cubes)} elapsed={r.get('elapsed')}s "
              f"host={r.get('hostname')}")
        for c in cubes:
            cid = c.get("id")
            prev = per_cube.get(cid)
            if prev is not None and prev["status"] != c["status"]:
                conflicts += 1
            if prev is None:
                per_cube[cid] = c
        if r["status"] == "SAT" and sat is None:
            sat = r
    reported = len(per_cube)
    unsat_cubes = sum(1 for c in per_cube.values()
                      if c["status"] == "UNSAT")
    seconds = [c.get("seconds", 0) for c in per_cube.values()]
    missing = (total - reported) if total is not None else None

    summary = []
    if sat is not None:
        summary.append(f"## Verdict: SAT (shard {sat['shard']}, "
                       f"cube {sat.get('sat_cube')})")
        summary.append(f"Gates (op, a, b) with 0=and, 1=or, 2=not; "
                       f"wire indices are base wires first, then gates "
                       f"in order:")
        summary.append(f"```\n{sat['gates']}\n```")
        summary.append(f"Independent simulation verify: {sat['verify']}")
    elif (total is not None and missing == 0 and conflicts == 0
            and unsat_cubes == reported):
        summary.append(f"## Verdict: UNSAT (complete coverage: "
                       f"{reported}/{total} cubes)")
        summary.append(f"Cubes proven UNSAT: {unsat_cubes}")
    else:
        summary.append("## Verdict: UNKNOWN (partial coverage or timeouts)")
        if total is not None:
            summary.append(f"Cubes proven UNSAT: {unsat_cubes} / {reported} "
                           f"reported of {total} total; missing "
                           f"{missing} cube(s); re-dispatch with more "
                           f"time or finer cubes for the rest.")
            if unsat_cubes < reported:
                summary.append(f"{reported - unsat_cubes} reported cube(s) "
                               f"unresolved (UNKNOWN / timed out).")
        else:
            summary.append(f"Cubes proven UNSAT: {unsat_cubes} / {reported} "
                           f"reported; run total unknown (no cubes.json "
                           f"or ncubes_total), so coverage cannot be "
                           f"certified; re-dispatch for the rest.")
        if conflicts:
            summary.append(f"WARNING: {conflicts} cube(s) reported with "
                           f"conflicting statuses across shards.")
    if seconds:
        ordered = sorted(seconds)
        summary.append(f"Cube seconds histogram: "
                       f"{seconds_histogram(seconds)}")
        summary.append(f"Cube seconds: n={len(ordered)} "
                       f"min={ordered[0]} "
                       f"median={ordered[len(ordered) // 2]} "
                       f"max={ordered[-1]}")
    text = "\n".join(summary)
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
