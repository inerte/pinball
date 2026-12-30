# Matrix B vs A Interleaved (`6d89217` vs `cee027a`) — Emilia 56/95

- **Date:** 2026-12-30 (pre-restart host window #2)
- **Variant A:** `cee027a` (merged PR #12)
- **Variant B:** `6d89217` (`perf/correctness`: `st_dev`+`st_ctime_ns` cache integrity, `overlay-template.json`, trace redaction, sequential `ready_path` after `connectBrowser()` when `restore_path` is unset)
- **Pass rate:** `1,235/1,235` passed (13 runs × 95), 0 failures, 0 flakes.

## Host Noise Caveat (`*`)

Rounds 1–2 occurred during a pre-restart system swap spike (`A-w8-warm-r1` `swap_delta=+1461.4 MiB`, `mem_free_min=30%`). Rounds 3–5 and both traced runs settled near zero swap delta. Both all-round and quiet-round (r3–r5) figures are reported below — zero runs dropped from `matrix-b.json`.

| Run | Wall (s) | Test Med (ms) | Test p95 (ms) | QEMU CPU Med % | RSS Max (MiB) | Swap Δ (MiB) | Mem Free Min % |
|---|---:|---:|---:|---:|---:|---:|---:|
| `B-w3-cold` | 151.78 | 3550 | 15224 | 97.2 | 3289 | -24.0 | 35 |
| `A-w8-warm-r1` | 51.66 | 3093 | 8955 | 345.3 | 5349 | +1461.4 | 30 |
| `B-w8-warm-r1` | 50.02 | 3383 | 8137 | 352.4 | 5220 | -16.0 | 40 |
| `B-w8-warm-r2` | 55.28 | 3460 | 11196 | 305.8 | 5583 | -24.0 | 41 |
| `A-w8-warm-r2` | 37.28 | 2360 | 5851 | 342.9 | 4979 | -16.0 | 42 |
| `A-w8-warm-r3` | 39.20 | 2477 | 6273 | 309.7 | 4851 | -8.0 | 42 |
| `B-w8-warm-r3` | 37.88 | 2427 | 6256 | 346.4 | 5023 | -8.0 | 42 |
| `B-w8-warm-r4` | 40.65 | 2303 | 7294 | 310.2 | 5046 | -8.1 | 42 |
| `A-w8-warm-r4` | 38.03 | 2325 | 5968 | 325.9 | 4650 | -40.1 | 42 |
| `A-w8-warm-r5` | 38.16 | 2502 | 6304 | 298.2 | 4895 | -8.0 | 42 |
| `B-w8-warm-r5` | 38.01 | 2375 | 6527 | 332.4 | 5103 | 0.0 | 42 |
| `A-w8-trace` | 40.90 | 2588 | 6767 | 291.9 | 4769 | -8.0 | 42 |
| `B-w8-trace` | 39.17 | 2349 | 6833 | 322.1 | 5155 | -24.0 | 42 |

- **All 5 rounds (`n=5`):** A med `38.16s` (mean `40.87s`), B med `40.65s` (mean `44.37s`).
- **Quiet rounds r3–r5 (`n=3`):** A `39.20, 38.03, 38.16s` (med `38.16s`), B `37.88, 40.65, 38.01s` (med `38.01s`).

## Traced Span Comparison (cumulative across 95 restores — NOT additive to wall)

| Span | A (`40.88s` wall) | B (`39.15s` wall) | Notes |
|---|---:|---:|---|
| `snapshot.restore` | 55,217.7 ms (388.6 med) | 76,556.2 ms (510.3 med) | +21.3s cum from sequential `ready_check` |
| `guest.ready_check` | 0.0 ms (0 calls) | **27,561.8 ms (167.2 med, 96 calls)** | Sequential `GET /signin` SSR (`restore_path` unset); 1 retry vs 27 in PR #12 Batch 1 |
| `cdp.connect` | 16,687.2 ms | 16,051.0 ms | — |
| `cdp.version_check` | 15,983.0 ms | 11,664.1 ms | — |
| `cdp.emulate_device` | 8,917.2 ms | 8,135.6 ms | — |
| `qemu.integrity_check` | 32.5 ms (0.2 med) | 28.1 ms (0.2 med) | Zero overhead from `st_dev`+`st_ctime_ns` |
| `qemu.verified_check` | 23.9 ms (0.1 med) | 21.3 ms (0.1 med) | Zero overhead |
| `qemu.create_overlay` | 514.9 ms (5.4 med) | 526.8 ms (5.4 med) | Zero overhead from `overlay-template.json` |
| `cli.qemu_tool_fingerprint` | 173.3 ms | 170.6 ms | Zero overhead |

*(Post-restart zero-swap measurements of B appear fresh in every subsequent Matrix C–G interleaved window.)*
