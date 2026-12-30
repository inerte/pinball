# Experiment 017: Measurement Methodology & Matrix A Baseline (`cee027a`)

- **Status:** Baseline A complete; methodology in force for Matrices B–H
- **Run data:** [2026-12-30-macos-m4-24gb-emilia-baseline-a](../runs/2026-12-30-macos-m4-24gb-emilia-baseline-a/report.md)
- **Owner:** `@benchmark` (branch `perf/measurement`)

## Purpose

Establish a reproducible baseline for the post-PR #12 code and the rules every candidate comparison must follow, so that wins and non-wins are reported honestly on a shared, noisy host.

## Setup

- Pinball `cee027aa78fd93c5bd7f28ccd2027298679226d1` built with `cargo build --release --locked` + `node runtime/scripts/build.mjs`.
- Runtime files copied byte-for-byte into `emilia-wt-perf/pinball/node_modules/pinball-runtime/` (the previously installed copy differed in `qemu.py`, so the cache was cleared first). SHA-256 of all runtime files are stored in `baseline.json`.
- Emilia `0fa43fad` (56 scenarios, 95 executions: 56 Desktop Chrome + 39 iPhone 15, 18 device-isolated snapshots). Emilia production code is never modified; only `max_concurrent` in `pinball.toml` is varied and restored after each run.

## Results (855/855 passed)

| Config | n | Wall (s) |
|---|---:|---|
| `w=3` cold (18 snapshots built) | 1 | 113.80 |
| `w=3` warm | 2 | 61.82, 66.30 (med 64.06) |
| `w=8` warm | 5 | 37.99, 39.75, 40.63, 42.15, 43.23 (**med 40.63**, mean 40.75) |
| `w=8` warm traced | 1 | 42.79 (`avg_conc=7.43`) |

## Findings

1. **PR #12's headline `w=8` figure (`37.79s`, ±0.20s over 3 runs) sits at the optimistic edge of today's distribution.** Under the current host load the same code ranges `37.99–43.23s` (spread `5.24s`, 13%). The best run matches PR #12; the median is `~7%` slower. Any candidate claiming a gain below ~`3s` at `w=8` cannot be distinguished from noise with fewer than 5 interleaved runs.
2. **Host is not quiescent.** Swap was already `~13.2 GiB / 14 GiB` before the run, free memory fell `51% → 33%` at `w=8`, and swap deltas of `+339 MiB` / `+146 MiB` coincide with the two slowest `w=8` runs (`42.15s`, `43.23s`). We record swap delta and `mem_free_pct` per run so these can be excluded or flagged, never silently dropped.
3. **Cumulative vs wall time.** At `w=8` the traced run has `309.0s` cumulative `test.total` over `42.76s` wall (`avg_conc=7.43`). Span totals (e.g. `snapshot.restore` `58.8s`, `cdp.connect` `17.1s`) are cumulative across concurrent workers and must not be subtracted from wall time or summed across optimizations.
4. **Worker utilization is 32–61% per Playwright worker** (16 workers at `w=8`: 8 per device project), so wall time is bounded by the critical path/tail rather than average throughput. This is the opening for the scheduler workstream (Matrix F).

## Methodology Rules (applies to all later matrices)

- Same commit pinned per entry; exact runtime SHA-256 recorded; CLI rebuilt from that commit.
- Primary claims: **≥5 warm runs at `w=8`**, interleaved A/B (candidate and its baseline alternated) whenever both can share a warm cache; microbenchmarks only for screening.
- A change to `runtime/index.ts` or `runtime/qemu.py` changes the `runtime`/`provider` fingerprint and forces a cold rebuild: the cold run is reported separately and never mixed into warm statistics.
- Report min / median / mean / max / p95 of wall time, plus per-run test median/p95, QEMU CPU/RSS, swap delta, memory-free minimum, snapshot created/restored counts, pass counts.
- Failures are reported, not retried. A run with any failure is excluded from timing statistics and listed explicitly.
- Projections are labeled as such and never placed in `summary.json` or the leaderboard.
- Host noise (top CPU consumers, swap, memory pressure) snapshotted before/after each batch.
