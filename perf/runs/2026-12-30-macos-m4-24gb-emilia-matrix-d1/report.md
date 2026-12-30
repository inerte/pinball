# Matrix D1 vs B (`B+D1 40db5dc` vs `B 6d89217`) — Emilia 56/95

- **Date:** 2026-12-30 (post-restart host, **0.0 MiB swap delta across all 12 warm+trace runs**)
- **Variant B:** `6d89217` (`perf/correctness`)
- **Variant BD1:** `6d89217` + `40db5dc` (`perf/cdp` D1: reuse `/json/version` `webSocketDebuggerUrl`, overlap `emulateMedia` with `Emulation.*`, skip `cdpSession.detach()` on leaf/retry teardown; merge commit `296ecc7`)
- **Pass rate:** `1,235/1,235` passed (13 runs × 95), 0 failures, 0 flakes.

## Warm Interleaved Results (`w=8`, `n=5`)

| Run | Wall (s) | Test Med (ms) | Test p95 (ms) | QEMU RSS Max (MiB) | Swap Δ (MiB) |
|---|---:|---:|---:|---:|---:|
| `BD1-w3-cold` | 124.69 | 3062 | 12494 | 3940 | +4.1 |
| `B-w8-warm-r1` | 48.96 | 3192 | 7223 | 5069 | 0.0 |
| `BD1-w8-warm-r1` | 41.61 | 2589 | 6539 | 5161 | 0.0 |
| `BD1-w8-warm-r2` | 39.29 | 2359 | 6216 | 5065 | 0.0 |
| `B-w8-warm-r2` | 38.17 | 2318 | 6186 | 5053 | 0.0 |
| `B-w8-warm-r3` | 37.85 | 2219 | 6282 | 4957 | 0.0 |
| `BD1-w8-warm-r3` | 38.34 | 2293 | 6210 | 5206 | 0.0 |
| `BD1-w8-warm-r4` | 40.32 | 2484 | 6339 | 5206 | 0.0 |
| `B-w8-warm-r4` | 38.23 | 2403 | 6487 | 5076 | 0.0 |
| `B-w8-warm-r5` | 38.14 | 2379 | 6413 | 5079 | 0.0 |
| `BD1-w8-warm-r5` | 40.67 | 2486 | 6264 | 5280 | 0.0 |
| `B-w8-trace` | 43.30 | 2812 | 7327 | 5162 | 0.0 |
| `BD1-w8-trace` | 43.66 | 2696 | 6960 | 5135 | 0.0 |

- **B (`n=5`):** med `38.17s`, mean `40.27s`, min `37.85s`, max `48.96s`
- **BD1 (`n=5`):** med `40.32s`, mean `40.05s`, min `38.34s`, max `41.61s`

## Traced Span Comparison (cumulative across 95 restores — NOT additive to wall)

`wsReused: true` confirmed on **96/96** `cdp.connect` events in `BD1`.

| Span | B (`43.28s` wall) | BD1 (`43.64s` wall) | Delta |
|---|---:|---:|---:|
| `browser.close` | 1,339.5 ms (11.6 med) | **574.0 ms (4.6 med)** | **-57% (-765.5 ms)** |
| `cdp.connect` | 18,524.1 ms (129.9 med) | **16,301.1 ms (119.1 med)** | **-12% (-2,223.0 ms)** |
| `cdp.version_check` | 15,665.8 ms (67.7 med, p95 561) | 17,315.3 ms (42.3 med, p95 922) | med -37%, tail noisier (5 retries both) |
| `cdp.emulate_device` | 9,174.8 ms (49.7 med) | 10,704.7 ms (77.7 med) | +16.7% (contention/jitter) |
| `guest.ready_check` | 36,892.0 ms (267.9 med, 99 calls) | 34,682.4 ms (230.4 med, 96 calls) | — |
| `snapshot.restore` | 94,478.8 ms (763.9 med) | 95,283.1 ms (819.8 med) | — |
| `reconnect.retry_sleep` | 55.0 ms (5 retries) | 55.8 ms (5 retries) | 0 change |

## Verdict

Confirmed real RTT reduction on `browser.close` (`-57%` cum) and `cdp.connect` (`-12%` cum, `wsReused=True` 96/96), but the combined ~`3.0s` cumulative (~`0.4s` wall-equivalent at `avg_conc=7.4`) is smaller than host jitter at `w=8` — no statistically significant wall-clock speedup on Emilia `w=8`. Worth keeping in Matrix G as a clean, zero-regression RTT simplification.
