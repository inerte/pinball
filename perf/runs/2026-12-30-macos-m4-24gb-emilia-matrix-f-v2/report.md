# Matrix F v2: `legacy` vs `proj-lpt` vs `global-lpt` (Split Files `69f6709`)

- **Date:** 2026-12-30 (post-restart, **0.0 MiB swap** on all steady runs; max `-16.0 MiB` on r2)
- **Commit:** `03e23f1` (`B 6d89217` + `perf/scheduler 84b9852` + split-file fix `69f6709`)
- **Pass rate:** **`1,900/1,900` passed** (20 runs × 95), 0 failures, 0 flakes.
- **Matrix F v1 (`329ec08`) fix confirmation:** Splitting monolithic `schedule*.spec.ts` into one ~53 KB file per execution eliminated the `2.6×–4.4×` Playwright monolith stall (`proj-lpt` `87.85–90.74s → 33.35s`, `global-lpt` `152.15–157.67s → 36.95s`).

## Rotated Interleaved Results (`w=8`, `n=5`, same commit & warm cache)

| Mode | Cold (s) | Min (s) | Med (s) | Mean (s) | p95 (s) | Max (s) | Tests/s | Workers | Tail Spread (busy) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`legacy` (zero-padded `case-00..55.spec.ts`)** | **103.78** | **31.52** | **32.01** | **32.37** | **33.70** | **33.99** | **2.97** | 16 | 12.6–18.1s |
| `proj-lpt` (split files, LPT per project) | — | 31.65 | 33.35 | 33.08 | 34.10 | 34.25 | 2.85 | — | — |
| `global-lpt` (split files, single project) | — | 35.10 | 36.95 | 36.59 | 37.03 | 37.03 | 2.57 | **8** | **32.86–33.30s** |

*(Gate runs: `proj-lpt` `33.52s`, `global-lpt` `36.00s`; seed `legacy` `34.23s`.)*

## Why `global-lpt` Lost Despite Perfect Load Balancing (Traced)

| Span | `legacy` (`33.89s` wall) | `global-lpt` (`35.98s` wall) | Delta |
|---|---:|---:|---:|
| `avg_active_concurrency` | 7.35 | **7.62** | +0.27 (better balance!) |
| `qemu.worker_init` | 16 (`399.8ms`) | **8 (`190.5ms`)** | **-52%** |
| **`test.total` (cumulative)** | **239,369.1 ms** | 264,591.3 ms | **+25.2s (+10.5%)** |
| `snapshot.restore` | 64,810.7 ms (363.8 med, 1818 p95) | 78,069.2 ms (498.4 med, 2651 p95) | **+13.3s** |
| `cdp.emulate_device` | 6,799.5 ms (43.0 med) | 11,168.9 ms (65.4 med) | +4.4s |
| `cdp.connect` | 11,876.2 ms (60.0 med) | 15,469.9 ms (82.0 med) | +3.6s |
| `guest.ready_check` | 22,902.0 ms (99.0 med) | 25,520.5 ms (141.0 med) | +2.6s |
| `step.verify` | 140,749.8 ms | 150,170.2 ms | +9.4s |
| `step.mutate` | 47,484.3 ms | 54,499.6 ms | +7.0s |

## Verdict

Classic simulation-vs-reality lesson: `global-lpt` **did** halve worker spawns (`16 → 8`) and achieve near-zero tail imbalance (`32.86–33.30s` busy across all 8 workers, `avg_conc=7.62`). However, starting the 8 heaviest tests together at `t=0` and interleaving Desktop Chrome + iPhone 15 snapshots raised total cumulative execution work by **`+25.2s (+10.5%)`**, overwhelming the `~2s` tail-waste reduction. **`legacy` (`32.01s` med, `31.52s` min, `2.97 tests/s`!) beats both `proj-lpt` (`+1.34s` med) and `global-lpt` (`+4.94s` med) on Emilia `w=8`.**

**Recommendation:** Keep `PINBALL_SCHEDULER=legacy` (zero-padded filenames) as the default — keep `proj-lpt`/`global-lpt` strictly opt-in for high-core (`w>=16`) hosts where project-boundary idle tails dominate.
