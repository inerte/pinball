# Matrix E1 vs B (`B+E1 4d86b96` vs `B 6d89217`) — Emilia 56/95

- **Date:** 2026-12-30 (post-restart, after pruning old non-B snapshots -> `66 GiB` free before run; **0.0 MiB swap** on all but 1 run at `-8.0 MiB`)
- **Variant B:** `6d89217` (`perf/correctness`)
- **Variant BE1:** `6d89217` + `4d86b96` (`perf/virtualization` E1: in-process `libc.clonefile(2)`, `ensure_overlay_template()` + `{key}.overlay.lock` merged with `overlay-template.json` + `strict_integrity()`, `cache.no-flush=on` on disposable leaf clones only; merge commit `ec55405`, `cache-test.py` passed)
- **Pass rate:** `1,235/1,235` passed (13 runs × 95), 0 failures, 0 flakes.

## Warm Interleaved Results (`w=8`, `n=5`)

| Run | Wall (s) | Test Med (ms) | Test p95 (ms) | IO Med (MB/s) | IOPS Med | Pageins | Compressions | RSS Max (MiB) | Swap Δ (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `BE1-w3-cold` | 106.78 | 2403 | 11912 | — | — | — | — | 2866 | 0.0 |
| `B-w8-warm-r1` | 33.98 | 2067 | 5700 | 420.7 | 18329 | 963,789 | 878,710 | 5256 | 0.0 |
| `BE1-w8-warm-r1` | 33.86 | 1932 | 5484 | 483.7 | 18610 | 1,201,464 | 743,117 | 6967 | 0.0 |
| `BE1-w8-warm-r2` | 33.54 | 1950 | 5484 | 471.3 | 18452 | 1,126,018 | 801,431 | 6388 | 0.0 |
| `B-w8-warm-r2` | 34.12 | 1994 | 5667 | 451.8 | 17981 | 1,027,169 | 520,324 | 6680 | 0.0 |
| `B-w8-warm-r3` | 33.29 | 2012 | 5604 | 452.0 | 17634 | 1,003,234 | 380,923 | 6964 | 0.0 |
| `BE1-w8-warm-r3` | 33.62 | 1891 | 5502 | 440.6 | 18693 | 1,126,986 | 684,981 | 7223 | 0.0 |
| `BE1-w8-warm-r4` | 33.86 | 2076 | 5459 | 455.5 | 19127 | 1,141,868 | 818,236 | 6971 | 0.0 |
| `B-w8-warm-r4` | 33.90 | 2015 | 5691 | 440.5 | 16829 | 999,336 | 472,227 | 6873 | 0.0 |
| `B-w8-warm-r5` | 33.50 | 1994 | 5700 | 423.4 | 17049 | 1,001,989 | 525,243 | 6986 | 0.0 |
| `BE1-w8-warm-r5` | 34.32 | 2123 | 5551 | 483.7 | 19075 | 1,132,506 | 829,399 | 7076 | -8.0 |
| `B-w8-trace` | 33.46 | 1951 | 5611 | — | — | — | — | 6704 | 0.0 |
| `BE1-w8-trace` | 34.23 | 2154 | 5582 | — | — | — | — | 7326 | 0.0 |

- **B (`n=5`):** med `33.90s`, mean `33.76s`, min `33.29s`, max `34.12s`
- **BE1 (`n=5`):** med `33.86s`, mean `33.84s`, min `33.54s`, max `34.32s`

*Note on cross-window baseline shift:* Same-commit `B` dropped from `38.02s` (Window #4, `38 GiB` free disk, `5.1 GiB` peak RSS) to **`33.90s`** (Window #6, `66 GiB` free disk, `6.98 GiB` peak RSS, zero swap). This directly illustrates why interleaved A/B within a single window is mandatory — comparing `BE1` (`33.86s`) against an earlier window's `B` (`38–40s`) would have falsely attributed a host-level `~4–6s` shift to E1.

## Traced Span Comparison (cumulative across 95 restores — NOT additive to wall)

| Span | B (`33.44s` wall) | BE1 (`34.21s` wall) | Delta |
|---|---:|---:|---:|
| `qemu.create_overlay` | 555.7 ms (**5.51 med**, 8.43 p95, 15.93 max) | **35.3 ms (0.27 med, 0.75 p95, 1.23 max)** | **-93.6% (20.4× med)** |
| `vm.boot_rpc` | 12,240.0 ms (128.78 med) | **11,810.6 ms (123.43 med)** | **-5.35 ms med** |
| `qemu.process_start` | 9,567.2 ms (100.83 med) | 9,614.6 ms (101.60 med) | — |
| `qemu.load_state` | 1,775.7 ms (18.16 med) | 1,808.5 ms (18.49 med) | — |
| `guest.ready_check` | 23,696.5 ms (116.21 med) | 25,382.6 ms (130.39 med) | — |
| `op:browser.goto` | 26,284.6 ms (139.18 med) | 27,861.8 ms (142.85 med) | — |
| `op:http.read` | 13,702.1 ms (38.77 med) | 13,218.7 ms (38.00 med) | — |

## Verdict

`libc.clonefile(2)` + `ensure_overlay_template()` deliver a genuine **`20.4×` median speedup on `qemu.create_overlay` (`5.51ms → 0.27ms`, `-520ms` cum, max `15.93ms → 1.23ms`)** and shave **`5.35ms` median** off `vm.boot_rpc`. End-to-end wall time at `w=8` is identical to same-window `B` (`33.86s` vs `33.90s` med), consistent with QEMU being ~5% of total runtime. Notice `BE1` cold build was `106.78s` (fastest recorded). Keep in Matrix G.
