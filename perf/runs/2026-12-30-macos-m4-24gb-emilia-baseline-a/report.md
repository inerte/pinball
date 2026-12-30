# Matrix A Baseline (`cee027a`) — Emilia 56/95 on Mac mini M4

- **Date:** 2026-12-30 (UTC `04:58–05:06`)
- **Pinball commit:** `cee027aa78fd93c5bd7f28ccd2027298679226d1` (merged PR #12 on `main`, branch `perf/measurement`)
- **Emilia worktree:** `/Users/julionobreganetto/dev/emilia-wt-perf` (`0fa43fad`, exact `cee027a` runtime synced into `node_modules/pinball-runtime/`)
- **Versions:** QEMU `11.2.0` HVF (`mmap-v2`), Node `v24.15.0`, Playwright `1.65.1`, rustc `1.94.0`, Python `3.9.6`, guest Chromium `156.0.8078.159`
- **Host condition:** macOS `27.2.1` (`26B131`), Apple M4 (`10` cores: 4P+6E), `24 GiB` RAM, `~48–57 GiB` free disk. Shared host had pre-existing background load (dev servers in separate worktrees, Chrome, `WindowServer`, swap already `13.17 → 13.63 GiB`, `mem_free_pct` `51% → 42%`, dipping to `33%` under `w=8`).

## Runtime SHA-256 Verified

- `index.js`: `7aa3428c0745d5f6c0a69c752f128e404268ce5378cf4fb4cbd47eab28f97f59`
- `index.ts`: `c11a3c6a565549b1ac8cf64861516c282a81769928ffecc9c0643b549e441f4e`
- `qemu.py`: `ff4b87238cb8539b4282e5b15e836b033bc8c633c2c4a6bc104a6eb97066aa48` (includes PR #12 `mock_server.set_scope({})` fix)
- `mock_server.py`: `a742ff667437ae5258d7e23f2dea7612e2aea0ef698024ff5c5fade1bc556e6f`

## Measured Results (855/855 passed, 0 failures, 0 flakes)

| Run | Workers | Cache | Wall (s) | Tests/s | Created | Restored | Test Med (ms) | Test p95 (ms) | QEMU RSS Max (MiB) | Swap Δ (MiB) | Mem Free Min % |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `w3-cold-1` | 3 | cold | 113.80 | 0.83 | 18 | 111 | 2758 | 11592 | 2851 | -8.0 | 37 |
| `w3-warm-1` | 3 | warm | 66.30 | 1.43 | 0 | 95 | 1435 | 4469 | 2610 | 0.0 | 37 |
| `w3-warm-2` | 3 | warm | 61.82 | 1.54 | 0 | 95 | 1276 | 4442 | 2618 | 0.0 | 38 |
| `w8-warm-1` | 8 | warm | 42.15 | 2.25 | 0 | 95 | 2774 | 6474 | 4614 | +339.3 | 33 |
| `w8-warm-2` | 8 | warm | 39.75 | 2.39 | 0 | 95 | 2433 | 6205 | 4688 | -16.0 | 34 |
| `w8-warm-3` | 8 | warm | 37.99 | 2.50 | 0 | 95 | 2377 | 5984 | 4444 | 0.0 | 34 |
| `w8-warm-4` | 8 | warm | 40.63 | 2.34 | 0 | 95 | 2760 | 6409 | 4360 | 0.0 | 34 |
| `w8-warm-5` | 8 | warm | 43.23 | 2.20 | 0 | 95 | 2783 | 6585 | 4755 | +146.5 | 33 |
| `w8-trace-1` | 8 | warm+trace | 42.79 | 2.22 | 0 | 95 | 2660 | 6598 | 4446 | 0.0 | 34 |

- **`w=3` warm median (`n=2`):** `64.06s` (`61.82–66.30s`)
- **`w=8` warm median (`n=5`):** **`40.63s`** (mean `40.75s`, min `37.99s`, max `43.23s`, p95 `43.02s`, `2.34 tests/s`)
- **Snapshot cache after cold build:** `18` snapshots, `39.33 GB` conservative APFS allocated bytes, `51.13 GB` free on filesystem.

## Traced Breakdown (`w8-trace-1`, `42.76s` wall, `avg_conc=7.43`, `max_conc=10`)

*Cumulative sums across concurrent workers are NOT additive to wall-clock time.*

| Span | Count | Total (ms) | Med (ms) | p95 (ms) | Max (ms) |
|---|---:|---:|---:|---:|---:|
| `test.total` | 95 | 309,006.5 | 2,658.3 | 6,590.5 | 9,243.6 |
| `step.verify` | 544 | 199,932.1 | 168.4 | 1,293.0 | 3,804.9 |
| `step.observe` | 1,971 | 159,001.0 | 8.3 | 228.1 | 3,774.3 |
| `step.mutate` | 398 | 81,261.5 | 116.4 | 760.5 | 1,751.9 |
| `snapshot.restore` | 95 | 58,785.9 | 495.6 | 1,270.2 | 2,268.4 |
| `cdp.connect` | 95 | 17,104.0 | 130.8 | 426.9 | 752.1 |
| `cdp.version_check` | 95 | 16,593.6 | 87.3 | 527.0 | 865.8 |
| `vm.boot_rpc` | 95 | 16,550.9 | 165.8 | 270.3 | 374.3 |
| `qemu.process_start` | 95 | 12,410.6 | 120.2 | 217.2 | 336.5 |
| `cdp.emulate_device` | 95 | 8,425.6 | 55.9 | 274.5 | 324.9 |
| `qemu.load_state` | 95 | 2,996.4 | 24.6 | 61.1 | 101.6 |
| `snapshot.lookup` | 95 | 2,110.4 | 1.6 | 118.6 | 227.3 |
| `browser.close` | 95 | 1,752.0 | 14.8 | 48.4 | 74.4 |
| `worker.dispose` | 95 | 1,069.5 | 10.8 | 16.4 | 25.4 |
| `qemu.create_overlay` | 95 | 647.4 | 6.0 | 14.1 | 19.9 |
| `qemu.worker_init` | 16 | 621.5 | 33.4 | 72.8 | 73.1 |
| `cli.qemu_tool_fingerprint` | 1 | 272.1 | 272.1 | 272.1 | 272.1 |

`vm_ready_med_ms` and `guest_footprint_mb` are recorded as `null` in `summary.json` because this run did not execute the single-VM `microbench.py` probe.
