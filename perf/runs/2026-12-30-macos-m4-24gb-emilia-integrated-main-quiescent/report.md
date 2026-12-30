# Integrated `main` (`c59231d`) Quiescent Authoritative Baseline vs `cee027a`

- **Date:** 2026-12-30 (`15:48–16:00Z`)
- **Consolidated `main` commit:** `c59231d` (identical runtime/CLI code to `91217fd` — only docs/perf/AGENTS.md changed between `91217fd` and `c59231d`)
- **Previous baseline commit:** `cee027aa78fd93c5bd7f28ccd2027298679226d1` (PR #12)
- **Workload:** Emilia `0fa43fad` (56 scenarios, 95 executions: 56 Desktop Chrome + 39 iPhone 15, 9 branches / 18 device-isolated snapshots; zero Emilia production changes)
- **Pass rate:** **`1,520/1,520` passed (`100.00%`, 0 failures, 0 retries, 0 flakes)**

## Host Telemetry (Quiescent Mac mini M4)

| Metric | Before Window (`15:48Z`) | After Window (`15:58Z`) |
|---|---:|---:|
| System memory free % | 72% | 55% |
| Host swap used / total | `3,217.25 / 4,096.0 MiB` | `3,081.25 / 4,096.0 MiB` (`-136.0 MiB`) |
| Free disk (`/`) | `73 GiB` | `54 GiB` |
| Top external CPU | `24.2%` (`WindowServer`) | `99.6%` (`signpost_reporter` transient) |

## Summary (`w=3` Cold/Warm + `w=8` Interleaved `n=5`)

| Variant | Config | Cold (s) | Warm Min (s) | Warm Med (s) | Warm Mean (s) | Warm Max (s) | Tests/s (med) | Swap Δ (warm) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `prev` (`cee027a`) | `w=8`, `n=5` | `111.16` | `33.99` | `34.78` | `35.40` | `37.29` | `2.73` | `0.0 MiB` all 5 rounds |
| **`main` (`c59231d`)** | `w=8`, `n=5` | **`107.62`** | **`32.71`** | **`33.02`** | **`33.08`** | **`33.80`** | **`2.88`** | **`0.0` (r5 `-8.0 MiB`)** |
| **`main` (`c59231d`)** | `w=3`, `n=2` | **`107.62`** | `57.21` | **`59.95`** | `59.95` | `62.69` | `1.58` | `0.0` / `-8.0 MiB` |

`main` won **5/5** interleaved `w=8` rounds (`-1.76s` med / `-5.1%`, `-2.32s` mean / `-6.6%`, **`3.49×` faster** than the original `115.39s` baseline) — **even while restoring sequential `guest.ready_check` on all 95 runs and full cache integrity safeguards!**

## Per-Round Interleaved Results (`w=8` + `w=3`)

| Run | Wall (s) | Test Med (ms) | p95 (ms) | Max (ms) | Swap Δ (MiB) | QEMU RSS Max (MiB) | Pass |
|---|---:|---:|---:|---:|---:|---:|---:|
| `prev-w3-cold` | 111.16 | 2,497 | 11,901 | 15,054 | 0.0 | 2,827 | 95/95 |
| `main-w3-cold` | **107.62** | **2,289** | **11,751** | 15,862 | -128.0 | 2,870 | 95/95 |
| `prev-w8-warm-r1` | 36.18 | 2,057 | 5,630 | 7,996 | 0.0 | 5,690 | 95/95 |
| `main-w8-warm-r1` | **33.02** | 2,235 | **5,080** | **7,130** | 0.0 | 5,961 | 95/95 |
| `main-w8-warm-r2` | **32.80** | 2,164 | **5,026** | **7,382** | 0.0 | 5,885 | 95/95 |
| `prev-w8-warm-r2` | 33.99 | 2,008 | 5,232 | 8,076 | 0.0 | 6,718 | 95/95 |
| `prev-w8-warm-r3` | 34.76 | 2,053 | 5,499 | 7,800 | 0.0 | 6,710 | 95/95 |
| `main-w8-warm-r3` | **33.06** | 2,204 | **4,809** | **7,115** | 0.0 | 6,026 | 95/95 |
| `main-w8-warm-r4` | **32.71** | 2,104 | **4,815** | **7,096** | 0.0 | 5,890 | 95/95 |
| `prev-w8-warm-r4` | 34.78 | 2,054 | 5,380 | 8,052 | 0.0 | 6,647 | 95/95 |
| `prev-w8-warm-r5` | 37.29 | 2,282 | 5,889 | 8,399 | 0.0 | 5,823 | 95/95 |
| `main-w8-warm-r5` | **33.80** | **2,187** | **5,115** | **7,239** | -8.0 | 5,469 | 95/95 |
| `prev-w8-trace` | 49.22 | 2,910 | 12,546 | 18,335 | 0.0 | 6,544 | 95/95 |
| `main-w8-trace` | **33.84** | **2,354** | **5,170** | **7,086** | 0.0 | 5,707 | 95/95 |
| `main-w3-warm-r1` | 62.69 | 1,358 | 4,422 | 8,693 | 0.0 | 2,610 | 95/95 |
| `main-w3-warm-r2` | 57.21 | 1,070 | 4,031 | 6,252 | -8.0 | 2,634 | 95/95 |

## Traced `w=8` Span Breakdown (`prev` `49.22s` vs `main` `33.84s`)

| Span | `prev` (`cee027a`) n / tot / med | `main` (`c59231d`) n / tot / med | Delta |
|---|---:|---:|---|
| `test.total` | 95 / `362,363.4ms` / `2,908.48ms` | 95 / **`243,692.5ms` / `2,353.08ms`** | **`-32.8%` tot** (`-15.38s` wall) |
| `snapshot.restore` | 95 / `163,062.8ms` / `399.62ms` | 95 / **`60,779.5ms` / `358.65ms`** | **`-62.7%` tot** even WITH `ready_check` |
| `qemu.create_overlay` | 95 / `514.9ms` / `5.24ms` | 95 / **`47.4ms` / `0.39ms`** | **`-90.8%` tot (`13.4×` med)** |
| `cdp.version_check` | 127 / `23,374.0ms` / `29.44ms` | 95 / **`9,669.7ms` / `22.88ms`** | **`-58.6%` tot (`-32` calls)** |
| `cdp.connect` | 116 / `118,913.2ms` / `104.27ms` | 95 / **`11,189.5ms` / `57.35ms`** | **`-90.6%` tot (`-45.0%` med, `0` retries)** |
| `cdp.emulate_device` | 95 / `8,081.4ms` / `38.02ms` | 95 / **`6,233.6ms` / `34.39ms`** | **`-22.9%` tot** |
| `guest.ready_check` | 0 (skipped) | 95 / `20,856.4ms` / `87.08ms` | **Restored for correctness (PR #23)** |
| `browser.close` | 95 / `1,065.7ms` / `9.60ms` | 95 / **`506.1ms` / `4.36ms`** | **`-52.5%` tot (`-54.6%` med)** |
| `reconnect.retry_sleep` | 32 / `353.2ms` / `11.07ms` | **`0` / `0.0ms`** | **`-100%` (zero retries!)** |
| `step.verify` | 544 / `165,164.5ms` / `110.20ms` | 544 / `146,771.4ms` / `119.52ms` | `-11.1%` tot |
| `step.mutate` | 398 / `57,107.1ms` / `77.22ms` | 398 / `51,467.1ms` / `89.77ms` | `-9.9%` tot |

Raw traces and SVG timelines are stored in gitignored `perf/artifacts/2026-12-30-integrated-main-quiescent/`.
