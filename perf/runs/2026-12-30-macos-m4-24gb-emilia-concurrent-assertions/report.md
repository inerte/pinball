# Default Concurrent Assertions (`perf/assertions` vs `main` `e18f922`)

See [Experiment 007](../../experiments/007-assertion-concurrency-and-batching.md) for full design rationale, `STATE_TIMEOUT` compiler rule, `kern.ipc.somaxconn = 128` finding, and deferred deduplication policy.

## Emilia Interleaved Benchmark (`w=8`, `n=5`, quiescent host)

- **Workload:** Emilia `5b194168` with test-only `pinball/` migration (19 files, `+165 / -67`, zero Emilia prod code changes): 56 scenarios, 95 executions, 9 branches, 18 snapshots.
- **Pass rate:** `1,330 / 1,330` passed (0 failures, 0 flakes).
- **Swap delta:** `0.0 MiB` on every run (`2921.25 MiB` used before and after).
- **Host noise:** Idle before (top CPU `1.9%`, `1.5%`, `1.1%`) and after (`3.5%`, `1.8%`, `1.7%`).

| Variant | Cold `w=3` | Warm `w=8` Runs (`n=5`) | Warm Med | Mean | P95 | Tests/s |
|---|---:|---|---:|---:|---:|---:|
| `main` (`e18f922`) | 103.02s | 35.49, 33.92, 33.81, 34.34, 34.36s | **34.34s** | 34.38s | 35.26s | 2.77/s |
| **`perf/assertions`** | **101.95s** | **32.68, 32.20, 32.49, 32.42, 32.78s** | **32.48s** | **32.51s** | **32.76s** | **2.92/s** |
| **Delta** | **-1.08s (-1.0%)** | **5 / 5 rounds won (zero overlap)** | **-1.86s (-5.4%)** | **-1.87s (-5.4%)** | **-2.50s (-7.1%)** | **+5.4%** |

## Traced `w=8` Breakdown

| Span | `main` (`34.79s` wall) | `perf/assertions` (`42.05s` wall*) | Delta |
|---|---:|---:|---:|
| `step.verify` count | 585 | 428 | -157 |
| `step.verify` total | 141,251ms | **108,014ms** | **-23.5%** |
| `step.verify` median | 96.08ms | **57.64ms** | **-40.0%** |
| `step.observe` total | 121,023ms | 212,916ms | +75.9% (parallel contention) |
| `step.sequence` total | 143,761ms | 112,109ms | -22.0% |
| `snapshot.restore` total | 69,786ms | 128,435ms* | transient spike |

*\*The single traced `assertions` run hit a transient `snapshot.restore` spike (`42.05s` vs `32.20–32.78s` across all 5 untraced warm runs).*

## Synthetic Scaling Summary (`1..250`, 5ms HTTP, real Chromium)

Full raw JSON: [synthetic_scaling.json](synthetic_scaling.json). Aggregate median sum: **`10,548.27ms → 1,601.96ms` (`6.58×`)**.

- `http_distinct`: `n=10` **8.46×**, `n=50` **28.00×**, `n=100` **27.75×**, `n=250` **32.12×** (`43.95ms`, 0 `ECONNRESET`).
- `http_mixed_state` (`[A, B, C1(w), C2(w), D..N]`): `n=10` **4.51×** (`1.39×` vs PR #20 3-wave), `n=50` **15.33×**, `n=250` **23.03×**.
- `http_nested_state` (flat `t=0`): `n=50` **23.04×**, `n=250` **25.97×**.
- `http_failing_polled` (120ms timeout): `n=5` **4.89×**, `n=10` **9.94×**, `n=50` **`128.48ms`**.
- `browser_visible_role`: **1.34–1.98×** (`n=5..250`).
- `browser_visible_testid`: **1.63–2.11×** (`n=5..250`).
- `browser_nested_state` (flat `t=0`): **1.28–1.38×** (`n=5..250`).
