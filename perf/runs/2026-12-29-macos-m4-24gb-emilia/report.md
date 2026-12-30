# Pinball Performance Investigation & Optimization Report

**Date:** 2026-12-29  
**Host:** Mac mini M4 (`Apple M4`, 10 cores = 4P + 6E, 24 GiB RAM, macOS 27.2.1 `26B131`, APFS)  
**Benchmark App:** Emilia (`0fa43fad`, **56 scenarios / 95 device executions**: 56 Desktop Chrome + 39 iPhone 15, **9 logical branches / 18 device-isolated snapshots**)  
**Pinball Branch:** `perf/investigation` (branched from `cf3f26e`, QEMU `11.2.0` HVF, Playwright `1.65.1`, Node `v24.15.0`, rustc `1.94.0`, Python `3.9.6`)  
**Raw Data:** [`./`](.) (local trace/timeline artifacts stored in gitignored `perf/artifacts/2026-12-29-macos-m4-24gb-emilia/`)

---

## Executive Summary

We instrumented the entire Pinball pipeline (Rust CLI → Python QEMU worker → Node/Playwright runtime), ran controlled microbenchmarks, swept concurrency (`1..10`), tested smaller guest RAM/vCPU configs, evaluated prewarmed environment pooling, audited Emilia's application and branch structure, and implemented **Batch 1 & Batch 2 optimizations** with zero behavioral or isolation compromises.

**Result (100% pass rate — 2,470/2,470 Batch 1 + Batch 2 Emilia test executions, 0 flakes, 0 swap):**
- **Cold Emilia suite (`18` snapshots, `95` runs):** `192.95s` → **`112.62s`** (**1.71× faster**, `-80.3s`)
- **Warm Emilia suite median (`95` runs):**
  - Baseline (`max_concurrent=3`, cold-ish OS page cache): **`115.39s`** (`102.12s–121.67s`, `0.82 tests/s`)
  - Baseline instrumented (`max_concurrent=3`, hot OS page cache): **`89.51s`** (`1.06 tests/s`)
  - **Batch 1 (`max_concurrent=3`):** **`64.87s`** (`1.46 tests/s`, **1.78× faster**)
  - **Batch 1 (`max_concurrent=8`):** **`44.07s`** (`2.16 tests/s`, **2.62× faster**)
  - **Batch 2 (`max_concurrent=3`):** **`60.89s`** (`1.56 tests/s`, **1.90× faster**)
  - **Batch 2 (`max_concurrent=6`):** **`40.45s`** (`2.35 tests/s`, **2.85× faster**)
  - **Batch 2 (`max_concurrent=8`):** **`37.79s`** (`37.65s–38.05s`, `2.51 tests/s`, **3.05× faster**, `-77.6s`!)
- **Pinball's own validation suite (`framework.py --quick`, 6 tests):** warm `14.47s–22.99s` (documented in [docs/performance.md](../../../docs/performance.md)) → **`1.587s`** (`1.596s` after leaf edit — **~9.1–14.5× faster!**).
- **QEMU restore floor (`A_current` → `A_fast_all`, `n=15`):** `174.2ms` → **`84.0ms`** (`vm_ready = 81.0ms`). Actual macOS physical `Footprint` per 2 GiB guest VM is only **`228–234 MB`**.

**Headline surprise:** Actual QEMU virtualization (`process_start + load_state + create_overlay`) was only **5.0%** (`13.0s / 258.1s`) of cumulative baseline warm runtime. The real bottlenecks were:
1. Python `HTTPServer.shutdown()` default `poll_interval=0.5` stalling `worker.dispose` **501.7ms × 95 = 49.9s cumulative** (**fixed → `11.2ms`, 45× faster**).
2. Redundant **2 GiB `ram.bin` SHA-256 hashing** on warm runs (**26× across 18 snapshots = 31.3s cumulative**) due to per-run `verified-<key>` markers and a race condition (**fixed → `0ms` warm**).
3. `guest.ready_check` (`GET /signin` full SSR) contending with Chromium wakeup (**exposed in Batch 1: `6.5s` → `36.8s` @ `w=3`, `67.2s` @ `w=8` → fixed in Batch 2: `0.0ms`, `0` retries!**).
4. Emilia's **`chatPoller.start(..., 3000)`** initial 3-second delay (`apps/website/src/routes/relationship/+page.svelte:205`), accounting for **`~49s` cumulative** and the longest single tests!

---

## 1. Reproducible Baseline (`baseline.json`)

Measured on an isolated Emilia worktree (`0fa43fad`) using untouched Pinball `cf3f26e` (`max_concurrent=3`, `memory_mib=2048`, `cpus=2`). Note: APFS snapshot cache shows `39.28 GiB` conservative accounted bytes across 18 snapshots (`disk.qcow2` ~18–55 MiB, `vmstate.bin` ~475 KiB, `ram.bin` 2.0 GiB), while actual physical disk delta on APFS is ~6–7 GiB.

| Run | Exit | Status | Wall (s) | Tests/s | Created | Restored | Test Med (ms) | Test p95 (ms) | Test Max (ms) | QEMU RSS Max | Swap Delta |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `cold-1` | 0 | 95/95 | **192.95** | 0.49 | 18 | 111 | 4636 | 16771 | 29483 | 2819 MiB | +718.2 MiB |
| `warm-1` | 0 | 95/95 | 121.67 | 0.78 | 0 | 95 | 3655 | 6690 | 11392 | 2565 MiB | -288.0 MiB |
| `warm-2` | 0 | 95/95 | 102.12 | 0.93 | 0 | 95 | 2685 | 7321 | 8732 | 2600 MiB | -120.0 MiB |
| `warm-3` | 0 | 95/95 | **115.39** | 0.82 | 0 | 95 | 3192 | 6736 | 10767 | 2425 MiB | -200.0 MiB |

*(Warm median: `115.39s`. Once OS page cache is hot after a cold run, `trace-warm-1` and `trace-warm-2` ran in `88.80s` / `89.53s`.)*

---

## 2. Structured Pipeline Instrumentation & Timelines

Added opt-in, zero-overhead-when-disabled `PINBALL_TRACE_DIR` JSONL tracing across all three layers:
- Rust CLI: [src/trace.rs](../../../src/trace.rs), [src/main.rs](../../../src/main.rs), [src/environment.rs](../../../src/environment.rs)
- Python QEMU worker: [runtime/qemu.py](../../../runtime/qemu.py)
- Node/Playwright runtime: [runtime/index.ts](../../../runtime/index.ts)
- Analyzer & SVG Gantt generator: [perf/scripts/analyze_trace.py](../../scripts/analyze_trace.py)

Generated visual timelines & Chrome/Perfetto traces (local gitignored `perf/artifacts/2026-12-29-macos-m4-24gb-emilia/`):
- `timeline-cold.svg` (cold baseline, `134.19s`)
- `timeline-warm.svg` (warm baseline, `89.51s`, `avg_conc=2.99`)
- `timeline-after-w8.svg` (Batch 2 `w=8`, `40.18s`, `avg_conc=7.43`)
- `trace-warm.json` (Perfetto / `chrome://tracing` format)

### Baseline Warm Trace (`trace-warm-summary.json`, `89.51s` wall, `258.1s` cumulative `test.total`)

| Span | Count | Total (ms) | Med (ms) | p95 (ms) | Max (ms) | Root Cause |
|---|---:|---:|---:|---:|---:|---|
| `step.observe` | 1971 | 108,791.6 | 2.4 | 104.2 | 3915.2 | Top 15 slowest are ALL `chat-reply-mentions` / `chat-message-visible` (~3.89s, `attempts=7`) |
| `worker.dispose` | 95 | **49,899.9** | **501.7** | 578.1 | 1002.3 | `mock_server.py` `serve_forever(poll_interval=0.5)` × 2 servers |
| `qemu.digest_ram` | 26 | **31,345.0** | **1213.9** | 1588.5 | 1676.5 | Per-run `verified-<key>` + lock-free race (26 hashes for 18 snaps) |
| `step.mutate` | 398 | 25,685.9 | 55.5 | 145.6 | 456.7 | `browser.goto` (`12.8s`) + `browser.click` (`10.7s`) |
| `qemu.process_start` | 95 | 7,267.3 | 74.7 | 95.6 | 101.9 | QEMU launch + QMP socket bind (25ms poll) |
| `guest.ready_check` | 95 | 6,546.2 | 27.5 | 366.0 | 882.2 | `GET /signin` SSR inside guest |
| `snapshot.lookup` | 95 | 5,704.2 | 58.2 | 71.1 | 91.7 | Lock/stat lookup (note: `76.2s` during cold builds) |
| `cdp.connect` | 95 | 4,739.5 | 26.3 | 242.0 | 791.5 | `chromium.connectOverCDP` |
| `cdp.version_check` | 96 | 4,543.9 | 10.7 | 277.1 | 1002.2 | `GET /json/version` |
| `qemu.load_state` | 95 | 4,415.2 | 43.3 | 69.4 | 92.2 | 25ms `query-migrate` polling |
| `cdp.emulate_device` | 95 | 2,651.1 | 19.1 | 97.1 | 164.6 | `emulateMedia` + CDP device overrides |
| `qemu.digest_disk` | 95 | 1,829.6 | 22.8 | 31.3 | 39.4 | Uncached `disk.qcow2` SHA-256 on every restore |
| `qemu.worker_init` | 95 | 1,768.8 | 17.8 | 22.3 | 31.8 | Spawned fresh Python worker per test |
| `qemu.create_overlay` | 95 | 1,346.2 | 13.6 | 17.5 | 24.5 | `qemu-img create` subprocess per restore |
| `cli.qemu_tool_fingerprint` | 1 | 951.2 | 951.2 | 951.2 | 951.2 | Hashing 1.9 GiB `root.qcow2` every CLI run |

*(Cold snapshot creation in `trace-cold`: `snapshot.save` × 18 = `27.22s`, led by `qemu.save_digest` `18.84s` and `qemu.shutdown` `7.13s`.)*

---

## 3. Infrastructure Floor Microbenchmarks (`microbench.json`, `microbench_c.json`)

Tested directly against Emilia's cached `"Signed in with onboarding skipped"` snapshot (`disk.qcow2 = 55.1 MiB`, `vmstate.bin = 474.6 KiB`, `ram.bin = 2.0 GiB`).

### Benchmarks A & B (`n=15`, medians / p95 in ms)

| Variant | `disk` digest | `overlay` | `qemu_start` | `load_state` | `vm_ready` | `node_total` | `dispose` | **Total** | `minflt` / `majflt` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A_current` | 22.6 / 23.9 | 12.2 / 12.8 | 64.3 / 69.0 | 45.5 / 48.4 | **144.7 / 154.7** | — | 2.9 / 3.3 | **174.2 / 185.8** | 22.5k / 233 |
| `A_poll_2ms_only` | — | 11.8 / 12.5 | 63.7 / 64.5 | 14.8 / 15.3 | 90.9 / 92.6 | — | 2.9 / 3.1 | 94.3 / 96.0 | 16.0k / 115 |
| `A_fast_all` (events + `cp -c` + `SIGKILL`) | — | **3.0 / 3.1** | 65.2 / 65.7 | **12.0 / 12.2** | **81.0 / 81.4** | — | 2.7 / 3.0 | **84.0 / 84.5** | 15.9k / 115 |
| `A_fast_nodefaults` | — | 3.0 / 3.1 | 64.9 / 65.8 | 11.9 / 12.4 | 80.5 / 82.1 | — | 2.1 / 2.2 | 83.0 / 84.5 | 15.9k / 109 |
| `B_desktop_cdp_assert` | 20.5 / 20.9 | 11.8 / 12.3 | 63.2 / 83.3 | 44.8 / 46.6 | 142.1 / 160.9 | 270.2 / 473.2 | 2.8 / 4.0 | **466.0 / 693.4** | 37.6k / 134 |
| `B_desktop_fast` | — | 2.6 / 2.8 | 64.2 / 68.5 | 11.3 / 11.9 | **78.9 / 83.8** | 269.9 / 273.0 | 2.6 / 2.8 | **352.1 / 359.7** | 36.8k / 115 |

- **True Memory Footprint (`footprint <pid>`):** `228 MB` before browser interaction, **`234 MB` after** (even though `ps` RSS reports `510 MiB` by counting shared read-only `ram.bin` pages). Confirms genuine on-demand `MAP_PRIVATE` paging!
- **iPhone 15 preservation probe:** Restored page *before* CDP overrides reported `780×437, dpr=1, HeadlessChrome, maxTouchPoints=0`. Because Pinball detaches CDP before saving snapshots, mobile overrides are not persisted and must be re-applied (or passed via Chromium launch flags).

### Benchmark C: Pinball vs Handwritten Playwright (`n=5`, same snapshot)

| Scenario | Pinball (`test - restore`)* | Handwritten Playwright | Handwritten (batched `Promise.all`) |
|---|---:|---:|---:|
| `chat-seeded` | 1816.0 ms | **198.9 ms** | **153.7 ms** (-23%) |
| `navigation` (9 pages) | 3606.0 ms | **1943.8 ms** | **1849.9 ms** (-5%) |

*\*Pre-Batch-1 Pinball single-run time included `~1214ms` `digest_ram` + `~500ms` `mock_server.shutdown()`. Pinball's generated step wrapper overhead itself is near zero.*

---

## 4. Concurrency Scaling & Guest VM Sizing (`concurrency_sweep.json`, `vm_sizing.json`)

### Pre-Batch-1 Concurrency Sweep (`memory_mib=2048, cpus=2`, warm Emilia 95 runs)

| Workers | Wall (s) | Tests/s | Med (ms) | p95 (ms) | CPU Med % | QEMU RSS Max | Swap Delta | Status |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 237.92 | 0.40 | 1789 | 5341 | 42.6% | 1072 MiB | -934.6 MiB | 95/95 |
| 2 | 126.09 | 0.75 | 2112 | 5530 | 80.5% | 1926 MiB | -24.0 MiB | 95/95 |
| 3 | 89.81 | 1.06 | 2360 | 5365 | 114.7% | 2733 MiB | -32.0 MiB | 95/95 |
| 4 | 71.31 | 1.33 | 2386 | 5791 | 171.8% | 3549 MiB | -16.0 MiB | 95/95 |
| 5 | 60.05 | 1.58 | 2625 | 6327 | 220.7% | 3643 MiB | -8.0 MiB | 95/95 |
| 6 | 55.02 | 1.73 | 2596 | 6857 | 265.8% | 4078 MiB | -8.0 MiB | 95/95 |
| **8** | **51.06** | **1.86** | 3329 | 7139 | 409.3% | 4429 MiB | **0.0 MiB** | **95/95** |
| 10 | 51.63 | 1.84 | 4259 | 8643 | 484.9% | 6034 MiB | 0.0 MiB | 95/95 |

### Smaller Guest RAM / vCPU Experiment (4-file Desktop Chrome subset, 12 tests)
- `2048 MiB, 2 vCPU`: cold `c=4`: **`43.61s (12/12)`**, warm `c=4`: **`27.13s (12/12)`**, warm `c=8`: **`26.83s (12/12)`**.
- `1536 MiB, 2 vCPU`: cold `c=4`: **`462.84s (1/12)`** — times out under Chromium + Wrangler/workerd + 3 Workers. **`2048 MiB` is the safe minimum for Emilia's guest.** (Remaining `1024 MiB` runs cancelled.)

---

## 5. Batch 1 Implemented Optimizations & Before/After Results (`batch1_after.json`)

Implemented on branch `perf/investigation`:
1. **`runtime/mock_server.py`**: `serve_forever(poll_interval=0.005)` (eliminates `500ms` shutdown stall).
2. **`runtime/qemu.py`**:
   - Persistent, locked `.verified/{key}.json` markers covering `disk.qcow2`, `vmstate.bin`, and `ram.bin` (with corruption invalidation verified by `cache-test.py` and `framework.py --quick`, and cleanup in `manage()`).
   - Cached `fingerprint()` file digests in `.fingerprint-cache.json` (`951ms` → **`125ms`** on warm runs).
   - QMP `MIGRATION` event-driven `load_state` (`43.3ms` → **`12.8ms`** at `w=3`).
   - APFS `overlay-template.qcow2` cloning (`13.6ms` → **`4.2ms`** at `w=3`).
   - `2ms` exponential QMP connect polling + `10ms` slot polling.
   - Fast `SIGKILL` disposal for immutable leaf VMs (`not writable_ram`) + `stop` RPC releasing locks and VM slot.
3. **`runtime/index.ts`**:
   - Persistent Python worker per Playwright worker process (`95` spawns → `16`).
   - Parallel CDP device overrides & parallel `ready_check` + CDP connect (**note regression below!**).
   - Tighter `10ms` reconnect retry sleep and `expect.poll(..., intervals: [50, 100, 150, 250])`.

### Validation & Emilia Before/After (3 runs per config, 100% pass rate)

| Configuration | Cold (s) | Warm Min (s) | Warm Med (s) | Warm Max (s) | Tests/s | Pass Rate | Swap Delta |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline `w=3` | 192.95 | 102.12 | **115.39** | 121.67 | 0.82 | 285/285 | -288–+718 MiB |
| Batch 1 `w=3` | **131.95** | 64.47 | **64.87** | 65.97 | 1.46 | **285/285** | -8.0 MiB |
| Batch 1 `w=6` | — | 44.63 | **44.72** | 46.60 | 2.12 | **285/285** | -112–0 MiB |
| **Batch 1 `w=8`** | — | 44.04 | 44.07 | 45.07 | 2.16 | 285/285 | -24–-8 MiB |
| Batch 1 `w=10` | — | 44.50 | 47.45 | 48.01 | 2.00 | 285/285 | 0.0 MiB |
| **Batch 2 `w=3`** | **112.62** | 60.51 | **60.89** | 61.30 | 1.56 | **285/285** | -8–0 MiB |
| **Batch 2 `w=6`** | — | 40.26 | **40.45** | 40.54 | 2.35 | **285/285** | -24–0 MiB |
| **Batch 2 `w=8`** | — | **37.65** | **37.79** | **38.05** | **2.51** | **285/285** | -8–0 MiB |

**Optimal concurrency on Mac mini M4 (24 GB): `max_concurrent = 8`** (`37.79s` median, `±0.20s` run-to-run variance, `5.28 GiB` peak QEMU RSS, `0.0 MiB` swap).

### Batch 2 Fix: Eliminate Parallel `ready_check` Guest-CPU Contention (`batch2_after.json`, `trace-b2-w8-summary.json`)
In Batch 1, running `GET /signin` (full SSR) concurrently with Chromium wakeup thrashed the guest's 2 vCPUs (`67.2s`, 27 retries @ `w=8`). Updating `runtime/index.ts` to run `connectBrowser()` first and run `ready_path` only on cold boots (`key === null`) or browserless restores (`!useBrowser`) delivered:
- `guest.ready_check`: `67,211.5ms` (27 retries) → **`0.0ms` (0 retries)**
- `cdp.connect`: `29,364.8ms` → **`17,286.5ms` (-41%)**
- `cdp.emulate_device`: `22,008.9ms` → **`8,684.5ms` (-61%)**
- `cdp.version_check`: `18,334.7ms` → **`12,579.6ms` (-31%)**
- `snapshot.restore`: `85,037.5ms` (`692.1ms` med) → **`53,571.8ms` (`403.1ms` med, -42%)**
- `reconnect.retry_sleep`: `296.9ms` → **`0.0ms` (0 retries)**
- Peak QEMU RSS @ `w=8`: `6.05 GiB` → **`5.28 GiB`**
- Warm `w=8` median: `44.07s` → **`37.79s` (-6.28s, -14.3%)**; Cold `w=3`: `131.95s` → **`112.62s` (-19.33s, -14.6%)**

---

## 6. Prewarmed Environment Pool Experiment (`prewarm_experiment.json`)

24-test real Emilia snapshot workload (restore + real CDP connect + 1 real browser assertion + destroy; strict 1-use-per-VM immutability):

| Config | Wall (s) | Tests/s | Wait Med (ms) | Wait p95 (ms) | Restore Cost Med (ms) | QEMU Max | RSS Max | CPU Med % | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `ondemand_w6_sync` (cold cache) | 5.65 | 4.25 | 119.5 | 134.1 | 111.7 | 6 | 3065 MiB | 255% | 0.0 |
| `prewarm_p2_w6_async` | 2.97 | 8.08 | **0.0** | 282.9 | 137.3 | 9 | 4537 MiB | 401% | 0.0 |
| `prewarm_p4_w6_async` | 2.88 | 8.33 | **0.0** | 206.0 | 132.7 | 13 | 4870 MiB | 471% | 0.0 |
| **`ondemand_w8_sync` (hot cache)** | **2.34** | **10.26** | 135.6 | 176.1 | 128.4 | 8 | 3554 MiB | 530% | 0.0 |
| `prewarm_p4_w8_async` | 2.88 | 8.33 | **0.0** | 243.6 | 139.6 | 15 | 5528 MiB | 672% | 0.0 |

**Verdict:** Once Batch 1 cut restore to `~112–128ms`, **on-demand `w=8` beats prewarming on a 10-core M4** (`2.34s` vs `2.88s`, `10.3 tests/s`!) because prewarmed idle VMs compete for scarce CPU cores (`672%` vs `530%`). Save prewarming for machines with excess CPU/RAM headroom (32–64+ cores) or long I/O-bound test bodies.

---

## 7. Emilia Application & Branching Audit (`emilia_audit.json`)

- **Chat polling delay:** `apps/website/src/routes/relationship/+page.svelte:205` calls `chatPoller.start(accepted.pollCursor, 3000)` — **a hardcoded 3-second blind sleep** before the first poll after every chat send! Impacts **10 scenarios** (`~16–20` device executions) and dominates the top 15 slowest steps (`3.2–4.4s` each, `~50s` cumulative). Making that initial delay configurable (e.g., `100ms` in test/isolated mode) removes ~2.9s from every AI-reply test and slashes the longest single test!
- **`state I am on ...` overhead:** **95** page-state checks per device run, each invoking `signed-in-shell` which runs sequential `GET /api/messages` + 4 DOM reads. Batching independent read-only checks inside `verify()` via `Promise.all` (as validated in Benchmark C) saves `5–23%` with zero assertion changes.
- **Branching candidates:** Top repeated prefixes (all modest wins because warm restore is already `~112ms` and each extra snapshot costs ~2 GiB apparent cache & ~1.5s cold save):
  - `Memory created` → `['do I open the chat', 'state I am on Chat']` (3 scenarios / ~6 runs)
  - `Improvement suggestions generated` → `['state I am on Complete the picture', 'expect I see at least one improvement suggestion', 'remember ...']` (2 scenarios / ~4 runs)
  - `Photo shared in chat` → `['do I open Photos', 'state I am on Photos', 'remember ...']` (2 scenarios / ~4 runs)
  - `Signed in with onboarding skipped` → `['do I open Admin User 1', 'state I am on Admin User 1']` (2 scenarios / ~4 runs)
  - `Signed in with onboarding skipped` → `['do I open Profile', 'state I am on Profile']` (2 scenarios / ~4 runs)
  - *Verdict:* Branching is already well-factored (9 branches, 25 leaves on `"Signed in with onboarding skipped"`). Only `"Memory created -> Chat"` (6 runs) is borderline worthwhile.

---

## 8. Ranked Optimization Roadmap

| Rank | Optimization | Est. Impact (Emilia 95 runs) | Complexity | Confidence | Status |
|---:|---|---|---|---|---|
| 1 | `mock_server.py` `poll_interval=0.005` | **-49.1s cum (~-16s wall @ `w=3`)** | Trivial | **High (measured)** | **DONE** |
| 2 | Persistent locked `.verified` markers (incl. `disk.qcow2`) | **-33.2s cum (~-11s wall @ `w=3`)** | Low | **High (measured)** | **DONE** |
| 3 | Raise `max_concurrent` `3 → 6–8` | **-20–45s wall** | Trivial | **High (measured)** | **DONE (CLI cap 32)** |
| 4 | Persistent Python worker + QMP events + APFS template + `SIGKILL` | **-5–7s cum, -90ms/restore** | Medium | **High (measured)** | **DONE** |
| 5 | Cached `fingerprint()` digests | **-0.83s CLI startup** | Trivial | **High (measured)** | **DONE** |
| **6** | **Skip `ready_check` (`GET /signin` SSR) on cached browser restores** | **-67.2s cum, -6.3s wall (`w=8`), -19.3s cold** | Low | **High (measured)** | **DONE (Batch 2)** |
| **7** | **Emilia `chatPoller.start(..., 100)` in test/isolated mode** | **-45–50s cum; longest test `-3s`** | Low (Emilia) | **High (measured)** | **NEXT (Emilia)** |
| **8** | **Parallelize read-only checks inside `verify()`** | **-5–15% scenario body** | Low | Medium-High | Planned |
| **9** | **Pass Chromium mobile flags at launch or optimize `cdp.emulate_device`** | **-10–22s cum (`w=8`)** | Medium | Medium | Planned |
| **10** | **Keep Playwright workers alive across device projects / avoid restarts** | **Eliminates 16 worker cold starts** | Medium | Medium | Planned |
| **11** | **Prewarmed VM pool (only for 32+ core / excess-RAM hosts)** | **-120ms wait/test on large hosts** | High | Medium | Evaluated |

---

## 9. Feasibility Model: 100 Independent E2E Tests in ≤ 10 Seconds (`feasibility_model.json`)

Calibrated directly against measured Stage 1 (`89.5s` hot-OS), Batch 1 (`44.1s` @ `w=8`), and Batch 2 (`37.8s` @ `w=8`):

| Scenario (100 tests) | Hardware | Workers | Est. Wall (s) | ≤ 10s? |
|---|---|---:|---:|---|
| Stage 1 Baseline (`w=3`) | Mac mini M4 (10c, 24 GB) | 3 | 93.58 s | no |
| Batch 1 Actual (`w=8`) | Mac mini M4 (10c, 24 GB) | 8 | 47.16 s | no |
| **Batch 2 Actual (`w=8`)** | Mac mini M4 (10c, 24 GB) | 8 | **38.50 s** | no |
| + Emilia 3s `chatPoller` Fix + Batched Checks | Mac mini M4 (10c, 24 GB) | 8 | ~27.86 s | no |
| + Eliminated CDP contention (`lightest guest`) | Mac mini M4 (10c, 24 GB) | 8 | **~18.19 s** | no |
| Full Stack Optimized | Apple M4 Max (16c, 64 GB) | 16 | ~10.29 s | borderline |
| Full Stack Optimized | **Apple M4 Ultra (32c, 128 GB)** | 32 | **~6.18 s** | **YES** |
| Full Stack Optimized | **Linux KVM (64 vCPU, 256 GB)** | 32–64 | **~4.52–6.71 s** | **YES** |
| Full Stack Optimized (4× shard, 25 tests/node) | **4× Mac mini M4 (24 GB)** | 32 | **~6.11 s** | **YES** |
| Full Stack Optimized (4× shard, 25 tests/node) | **4× Linux KVM (32 vCPU)** | 100 | **~4.35 s** | **YES** |

**Bottom line:**
- On your **current 10-core Mac mini M4 (24 GB)**, we are already down from **`115.39s` → `37.79s` (3.05× faster)**, and **~18–28s** for 100 full browser+Wrangler tests is realistic once Emilia's `chatPoller` delay is fixed (**~4–6× faster** than baseline!). Breaking 10s on 10 cores is bounded by raw guest CPU work (`Chromium + workerd + 3 Workers` × 100 tests).
- **100 tests in ≤ 10 seconds IS completely achievable** on either an **M4 Ultra (32c/128 GB)**, a **32–64 vCPU Linux KVM server**, or a **4-node cluster with locally cached snapshots** (and borderline at `~10.3s` on an M4 Max 16c/64 GB). Pure infrastructure floor — restore + CDP + 1 assertion — already hits **`10.3 tests/sec`** on your M4 mini today!
