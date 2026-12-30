# Matrix C vs B (`B+C 98d5e81` vs `B 6d89217`) — Emilia 56/95

- **Date:** 2026-12-30 (post-restart host, **0.0 MiB swap delta across all 13 runs incl. cold**)
- **Variant B:** `6d89217` (`perf/correctness`)
- **Variant BC:** `6d89217` + `98d5e81` (`perf/assertions`: `polled`/`unpolled`/`barrier` waves with `Promise.allSettled` + wave-local unpolled dedupe; merge commit `214cb6e`)
- **Pass rate:** `1,235/1,235` passed (13 runs × 95), 0 failures, 0 flakes across all 266 `polled → unpolled` transitions.

## Warm Interleaved Results (`w=8`, `n=5`)

| Run | Wall (s) | Test Med (ms) | Test p95 (ms) | QEMU RSS Max (MiB) | Swap Δ (MiB) |
|---|---:|---:|---:|---:|---:|
| `BC-w3-cold` | 115.35 | 2739 | 12291 | 3034 | 0.0 |
| `B-w8-warm-r1` | 38.98 | 2583 | 6015 | 5077 | 0.0 |
| `BC-w8-warm-r1` | 40.96 | 2507 | 6436 | 5336 | 0.0 |
| `BC-w8-warm-r2` | 38.87 | 2418 | 6546 | 5294 | 0.0 |
| `B-w8-warm-r2` | 48.20 | 3049 | 9228 | 5148 | 0.0 |
| `B-w8-warm-r3` | 38.02 | 2345 | 5993 | 5247 | 0.0 |
| `BC-w8-warm-r3` | 39.16 | 2516 | 6364 | 5742 | 0.0 |
| `BC-w8-warm-r4` | 37.62 | 2239 | 5985 | 5493 | 0.0 |
| `B-w8-warm-r4` | 36.37 | 2234 | 6069 | 5029 | 0.0 |
| `B-w8-warm-r5` | 35.90 | 2207 | 6205 | 5229 | 0.0 |
| `BC-w8-warm-r5` | 36.69 | 2165 | 5834 | 5345 | 0.0 |
| `B-w8-trace` | 36.28 | 2150 | 6399 | 5168 | 0.0 |
| `BC-w8-trace` | 37.45 | 2156 | 5831 | 5540 | 0.0 |

- **B (`n=5`):** med `38.02s`, mean `39.49s`, min `35.90s`, max `48.20s`
- **BC (`n=5`):** med `38.87s`, mean `38.66s`, min `36.69s`, max `40.96s`

## Traced Span Comparison (cumulative across 95 runs — NOT additive to wall)

| Span | B (`36.26s` wall) | BC (`37.43s` wall) | Delta |
|---|---:|---:|---:|
| `step.verify` | 150,643.3 ms (119.2 med) | **140,733.2 ms (96.7 med)** | **-6.6% (-9.9s cum, -18.9% med)** |
| `step.observe` | 126,433.0 ms (5.9 med) | 173,122.0 ms (12.4 med) | +36.9% (overlapped concurrent calls inside 2-vCPU guest) |
| `browser.visible` | 41,962.5 ms (5.3 med) | 56,643.6 ms (10.4 med) | concurrent overlap |
| `http.read` | 16,811.1 ms (43.7 med) | 26,880.2 ms (78.1 med) | concurrent overlap |
| `browser.url` | 197.4 ms (1.1 med) | 5,931.1 ms (2.1 med) | concurrent overlap |
| `guest.ready_check` | 26,175.6 ms (95 calls) | 28,358.9 ms (99 calls) | 0 vs 4 retries |
| `deduped=True` hits | — | **0 / 1,971** | Emilia observations are distinct |

## Verdict

Wave parallelization cuts actual `step.verify` elapsed time (`-9.9s` cum, **`-18.9%` median**) with zero flakes across all 266 `polled → unpolled` transitions. On host-CPU-saturated `w=8` Emilia, overlapping calls inside 2-vCPU guests offsets that gain (`step.observe` contention), leaving end-to-end wall time within host noise (`-0.83s` mean, `+0.85s` med). Synthetic scaling (`bench_assertions.spec.mjs`) already demonstrated 1.5×–26× gains on HTTP-bound and duplicate-heavy suites; worth testing inside Matrix G combined with `@scheduler` (and evaluating at lower per-guest contention).
