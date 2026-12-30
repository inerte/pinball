# Matrix G vs B (`B+C+D1+E1+H` vs `B 6d89217`) — Emilia 56/95

- **Date:** 2026-12-30 (post-restart, `65 GiB` free disk before run, **0.0 MiB swap** on all runs except `G-w8-warm-r5` `-16.0 MiB`)
- **Variant B:** `6d89217` (`perf/correctness`)
- **Variant G (`b14cbcf`):** `6d89217` + `4d86b96` (`E1`) + `98d5e81` (`C`) + `40db5dc` (`D1`) + `ed0c6ba` (`H`), keeping `legacy` scheduler order per Matrix F v2 (`#48`). Pre-flight: `cargo test --locked` (26/26), `cache-test.py`, `verify.py`, `cdp/devices.test.mjs` (4/4), Playwright validation (16/16) all green; `sanitizeTraceString(label).slice(0, 80)` and `overlay-template.json` + `strict_integrity()` verified.
- **Pass rate:** `1,235/1,235` passed (13 runs × 95) + `95/95` Matrix H 2-shard smoke check (`1/2`: 49/49, `2/2`: 46/46, 0 overlap, union 95).

## Warm Interleaved Results (`w=8`, `n=5`)

| Round | B Wall (s) | G Wall (s) | G − B | B Med (ms) | G Med (ms) | B p95 (ms) | G p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| cold (`w=3`) | — | 104.34 | — | — | 2242 | — | 11762 |
| r1 | 35.07 | 33.79 | **-1.28s** | 2169 | 1753 | 6024 | 5430 |
| r2 | 33.48 | 32.97 | **-0.51s** | 1921 | 1797 | 5622 | 5234 |
| r3 | 33.67 | 33.10 | **-0.57s** | 2022 | 1810 | 5674 | 5430 |
| r4 | 33.67 | 32.51 | **-1.16s** | 2019 | 1742 | 5643 | 5283 |
| r5 | 33.77 | 34.20 | +0.43s | 2021 | 1900 | 5623 | 5730 |
| trace | 33.75 | 34.13 | +0.38s | 2043 | 1870 | 5627 | 5526 |

- **B (`n=5`):** med `33.67s`, mean `33.93s`, min `33.48s`, p95 `34.81s`, max `35.06s` (`2.82 tests/s`)
- **G (`n=5`):** **med `33.10s` (`-0.57s`, `-1.7%`), mean `33.31s` (`-0.62s`), min `32.51s`, p95 `34.12s`, max `34.20s` (`2.87 tests/s`)**
- G won **4/5 interleaved rounds** and cut per-test median duration from **`2,021ms` → `1,797ms` (`-11.1%`)** and p95 from `5,643ms` → `5,430ms`.

## Traced Span Comparison (cumulative across 95 restores — NOT additive to wall)

| Span | B (`33.73s` wall) | G (`34.11s` wall) | Delta |
|---|---:|---:|---:|
| `step.verify` (`@assertions`) | 140,348.4 ms (101.47 med) | **130,483.2 ms (81.36 med)** | **-7.0% (-19.8% med)** |
| `cdp.connect` (`@cdp` D1) | 14,582.8 ms (75.49 med) | **11,197.1 ms (59.21 med)** | **-23.2% (-21.6% med)** |
| `browser.close` (`@cdp` D1) | 1,020.4 ms (10.82 med) | **455.4 ms (4.01 med)** | **-55.4% (-62.9% med)** |
| `qemu.create_overlay` (`@virtualization` E1) | 564.8 ms (5.62 med) | **36.9 ms (0.29 med)** | **-93.5% (19.4× med)** |
| `cdp.emulate_device` | 6,523.5 ms (39.26 med) | **6,083.5 ms (37.87 med)** | -6.7% |
| `snapshot.restore` | 68,213.7 ms (439.60 med) | 71,580.2 ms (**411.84 med**) | med -6.3% |
| `guest.ready_check` | 24,246.4 ms (133.86 med, 95 calls) | 26,813.3 ms (**108.16 med**, 97 calls) | med -19.2%, 2 retries |
| `cdp.version_check` | 10,376.3 ms (26.51 med, 95 calls) | 14,968.4 ms (**25.46 med**, 101 calls) | 6 retries |

## Matrix H 2-Shard Smoke Check (on Matrix G warm cache)

- `--shard 1/2`: `exit=0`, `49/49 passed`
- `--shard 2/2`: `exit=0`, `46/46 passed`
- Overlap: `0`, Union: `95/95` — disjoint sharding verified end-to-end.
