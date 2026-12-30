# Experiment 002: Pipeline Overhead — Batch 1 & Batch 2

- **Status:** Shipped on `perf/investigation` (verified 2,470/2,470 Emilia runs, 0 flakes)
- **Run data:** [2026-12-29-macos-m4-24gb-emilia](../runs/2026-12-29-macos-m4-24gb-emilia/report.md)

## Hypothesis

Full-pipeline `PINBALL_TRACE_DIR` instrumentation showed QEMU itself was only **5.0%** (`13.0s / 258.1s`) of warm Emilia runtime. Removing non-VM stalls should cut warm runtime by ~3× without changing test semantics or isolation.

## Changes & Measured Results

| Change | Before | After | Verdict |
|---|---:|---:|---|
| `mock_server.py` `serve_forever(poll_interval=0.005)` | `worker.dispose` `49,900ms` (`501.7ms` med) | `1,074ms` (`11.2ms` med) | **Keep (45×)** |
| Persistent locked `.verified/{key}.json` (incl. `disk.qcow2`) | `digest_ram` `31,345ms` + `digest_disk` `1,830ms` | **`0ms` warm** | **Keep (corruption-verified)** |
| Cached `fingerprint()` digests (`.fingerprint-cache.json`) | `951ms` | `125–236ms` | **Keep (4–7×)** |
| QMP `MIGRATION` event-driven `load_state` | `45.5ms` med | `12.0ms` med (`A_fast_all`) | **Keep (3.8×)** |
| APFS `overlay-template.qcow2` cloning (macOS) | `12.2ms` med | `3.0ms` med (`A_fast_all`) | **Keep (4.1×)** |
| Persistent Python worker + `stop` RPC + `SIGKILL` leaf VM | 95 spawns (`1,769ms`) | 16 spawns (`492ms`) | **Keep** |
| Parallel `ready_check` (`GET /signin` SSR) + CDP connect | `6,546ms` (0 retries) | `36,815ms` (`w=3`), `67,212ms` (`w=8`, 27 retries) | **Reverted (Batch 2)** — thrashed guest 2 vCPUs |
| Skip `ready_path` SSR on cached browser snapshot restores | `67,212ms` (`w=8`, 27 retries) | **`0.0ms` (0 retries)** | **Keep (Batch 2)** |

## Overall Impact (Emilia 56 scenarios / 95 runs, Mac mini M4)

- **Cold (`w=3`):** `192.95s` → **`112.62s`** (**1.71×**)
- **Warm (`w=3`):** `115.39s` → **`60.89s`** (**1.90×**)
- **Warm (`w=8`):** `115.39s` (baseline `w=3`) → **`37.79s`** (**3.05×**, `±0.20s` variance)
- **Pinball `framework.py --quick`:** `14.47–22.99s` → **`1.587s`** (**~9–14×**)
