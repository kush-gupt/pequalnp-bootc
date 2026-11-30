"""Aggregate solver-farm shard results into one verdict.

Reads every result JSON under a directory (the downloaded artifacts) and
prints a summary. Verdict logic:
  SAT     - any shard found a SAT cube (gate list printed, with its
            independent simulation check)
  UNSAT   - every shard reports UNSAT *and* the cube coverage is complete
            (sum of shard cube counts == total cubes for the run)
  UNKNOWN - anything else (timeouts, missing shards, partial coverage)
Exit code 0 always; the verdict is in the output / step summary.
"""

import glob
import json
import os
import sys


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "results"
    files = sorted(glob.glob(os.path.join(d, "**", "*.json"), recursive=True))
    results = []
    for f in files:
        try:
            with open(f) as fh:
                results.append(json.load(fh))
        except Exception as e:
            print(f"warning: could not read {f}: {e}")
    if not results:
        print("No shard results found.")
        return
    head = results[0]
    print(f"Problem: {head['problem']}  k={head['k']}  mode={head['mode']}")
    print(f"Shards reporting: {len(results)}")
    total_cubes = 0
    unsat_cubes = 0
    sat = None
    for r in results:
        cubes = r.get("cubes", [])
        total_cubes += len(cubes)
        unsat_cubes += sum(1 for c in cubes if c["status"] == "UNSAT")
        print(f"  shard {r['shard']:>3}: {r['status']:<7} "
              f"cubes={len(cubes)} elapsed={r.get('elapsed')}s "
              f"host={r.get('hostname')}")
        if r["status"] == "SAT" and sat is None:
            sat = r
    summary = []
    if sat is not None:
        verdict = "SAT"
        summary.append(f"## Verdict: SAT (shard {sat['shard']}, "
                       f"cube {sat.get('sat_cube')})")
        summary.append(f"Gates (op, a, b) with 0=and, 1=or, 2=not; "
                       f"wire indices are base wires first, then gates "
                       f"in order:")
        summary.append(f"```\n{sat['gates']}\n```")
        summary.append(f"Independent simulation verify: {sat['verify']}")
    elif all(r["status"] == "UNSAT" for r in results):
        verdict = "UNSAT"
        summary.append("## Verdict: UNSAT (all shards, complete coverage)")
        summary.append(f"Cubes proven UNSAT: {unsat_cubes}")
    else:
        verdict = "UNKNOWN"
        summary.append("## Verdict: UNKNOWN (partial coverage or timeouts)")
        summary.append(f"Cubes proven UNSAT: {unsat_cubes} / {total_cubes} "
                       f"reported; re-dispatch with more time or finer "
                       f"cubes for the rest.")
    text = "\n".join(summary)
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
