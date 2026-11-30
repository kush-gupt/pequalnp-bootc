# Solver farm

Exact circuit-synthesis searches (CaDiCaL via python-sat) fanned out over
GitHub-hosted runners, so a hard instance gets dozens of parallel solver
processes instead of one workstation's cores.

## Layout (as pushed to the repo)

```
solver-farm/
  README.md            this file
  src/
    encoder.py         the exact-synthesis encoder (3 problem families)
    make_cubes.py      cube-and-conquer splitter + matrix/chunk builder
    solve_one.py       shard worker (solves one chunk of cubes)
    aggregate.py       verdict aggregator for shard result JSONs
.github/workflows/
  solve.yml            the farm workflow (setup -> matrix solve -> aggregate)
```

(In this local staging copy the same files sit at the staging root:
`src/...` and `.github/workflows/solve.yml`; on push, `src/` and this
README land under `solver-farm/` and the workflow's paths already point
at `solver-farm/src/`.)

## Problem families

| family   | shape                                                        | modes        |
|----------|--------------------------------------------------------------|--------------|
| `census` | side-s census table, 2s one-hot row/col wires, s^2 rows      | mono         |
| `table`  | n-input truth table (integer), inputs + const0/const1 wires  | mono, gen    |
| `edge`   | edge function of a graph on n vertices, inputs + const wires | mono, onenot |

`mono` = AND/OR circuits, `gen` = AND/OR/NOT, `onenot` = AND/OR/NOT with
exactly one NOT gate. `k` is the gate count being tested: SAT means a
circuit with k gates exists (gate list is printed and independently
re-verified by simulation), UNSAT means none does.

## How to dispatch a run

Actions tab -> **solve** -> Run workflow, or:

```
gh workflow run solve.yml --repo <owner>/<repo> \
  -f family=census -f table=1885488332 -f side=6 \
  -f k=15 -f mode=mono -f cube_spec=g0 -f shards=32 -f cube_minutes=10
```

Inputs: `family`, `table` (decimal integer), `side`, `n`, `edges`
(`"0-3,1-3,..."`), `k`, `mode`, `cube_spec`, `shards`, `cube_minutes`,
`seed_base`.

### Cube-and-conquer vs portfolio

- `cube_spec=g0` (default): the search space is split by fixing gate 0's
  (op, operand1, operand2) choice — 156 cubes for the census family,
  72–120 for the others. Cubes are disjoint and covering (only
  combinations the encoding itself forbids are omitted: operand order
  symmetry for AND/OR, sel2 == sel1 for NOT), so all-cubes-UNSAT proves
  the whole problem UNSAT. `g0a` fixes only gate 0's (op, operand1);
  `g0g1` fixes gates 0 and 1 (tens of thousands of cubes — the setup job
  chunks them across however many shards you ask for).
- `cube_spec=none`: no splitting; each shard attacks the whole problem
  with a different solver seed/phase (portfolio sharding).

The setup job partitions cubes into at most `shards` balanced chunks
(GitHub's matrix cap is 256 jobs). Each shard job runs up to 3 solver
processes in parallel (standard runners have 4 vCPUs), gives each cube
`cube_minutes`, and stops at the first SAT cube or a ~65-minute internal
deadline. Rule of thumb: `ceil(cubes/shards/3) * cube_minutes` should
stay under ~55 minutes.

### Worker time limits (v2)

Each cube runs in its own subprocess/process group and the per-cube
limit is enforced by the parent with an OS-level kill of the process
group — v1's in-solver timer interrupt proved unreliable (the first
farm run lost all 20 shards to the job timeout with no results). The
shard's result JSON is rewritten incrementally after every cube, so a
timed-out or killed shard still uploads its partial coverage (finished
cubes keep their verdicts; the rest read UNKNOWN with `timeout: true`).

Local tests (cube counts, known SAT/UNSAT instances, cube coverage,
CLI end-to-end, and a forced-timeout regression on a hard census cube):

```
uv venv .venv && uv pip install --python .venv/bin/python "python-sat>=1.8"
.venv/bin/python tests/run_tests.py
```

## How results come back

Each shard uploads a `result-<shard>` artifact (JSON: per-cube status,
and on SAT the gate list plus a simulation re-verification). The final
**aggregate** job merges them and writes the verdict into its log and the
run's step summary: SAT with the gate list, UNSAT (only on complete cube
coverage), or UNKNOWN with the proven-UNSAT cube count. Artifacts can
also be downloaded and re-aggregated locally:

```
gh run download <run-id> --repo <owner>/<repo> --pattern 'result-*' --dir results
python3 src/aggregate.py results
```

## Cost model

The workflow is designed for a **public** repository: standard
GitHub-hosted runners (4 vCPU) are free for public repos, including
generous matrix parallelism. A 32-shard dispatch puts 32 runners /
96 concurrent solver processes on one instance at no cost. On a private
repo the same dispatch would burn roughly 32 x ~65 = ~2,000
Actions minutes — do not run it there.

## Approval / first use

This farm was built and tested locally first. Pushing it to the public
repo `kush-gupt/pequalnp-bootc` and dispatching the first run were
explicitly approved by the repo owner ("Allow GitHub action solver farm
on the bootc repo", 2026-11-29). Nothing in the payload contains
credentials or private data — problem specs are public fleet data.
