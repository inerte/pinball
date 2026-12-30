# Experiment 013: Critical-Path Scheduling & Unified Worker Dispatch

- **Status:** Implemented on `perf/scheduler` — **simulation complete; physical Matrix F measurement pending `@benchmark`**
- **Simulation script:** [perf/scripts/simulate_scheduler.py](../scripts/simulate_scheduler.py)
- **Baseline data:** PR #12 (`cee027a`) `perf/runs/2026-12-29-macos-m4-24gb-emilia/batch2_after.json` + `trace-b2-w8-summary.json` + `trace-cold-summary.json` + local `trace-warm.json`

## Root Causes Found in PR #12 Trace Data

1. **Lexicographical spec filename scrambling (`src/backend.rs`):** Pinball emitted `case-0.spec.ts .. case-55.spec.ts`. Playwright sorts matched files lexicographically (`0, 1, 10, 11..19, 2..`), verified in `trace-warm.json`, scrambling test order and placing long tests near the tail (`Sending a photo` 5.24s finished last at `87.63s`; `Pending onboarding` 5.51s started at `32.17s` in `trace-b2-w8`).
2. **Project-boundary tail waste & doubled worker spawns (`src/backend.rs`):** Multi-project `playwright.config.ts` spawns separate worker groups per device (`16` Python QEMU workers for `w=8` in `trace-b2-w8-summary.json`, `6` for `w=3` in `trace-warm.json`) and drains project 0 before pulling project 1. Above `w=16`, the project boundary dominates total makespan.
3. **High duration predictability:** Cross-run Pearson correlation across `batch2_after.json` is **`0.9919`** (`w8 r1 vs r2`), **`0.9882`** (`r1 vs r3`), **`0.9933`** (`r2 vs r3`), and **`0.9378`** cross-concurrency (`w3 r1 vs w8 r1`). Emilia's 20 AI-reply scenarios (3s `chatPoller` wait) average **`5,409ms`** (min `4,064ms`, max `8,338ms`) vs **`2,143ms`** for all other 75 runs. By contrast, generic static op-count only correlates at `r = 0.287` because it cannot see runtime polling waits.
4. **Cold-run lock contention (`trace-cold-summary.json`):** At `w=3`, `qemu.lookup` accumulated **`70,714.9ms`** (`p95 = 4,919.6ms`, `max = 9,016.3ms`) waiting behind unbuilt shared parent branches (`Signed out` → `Signed in with onboarding skipped`).

## Discrete-Event Simulation (Reproducible via `simulate_scheduler.py`)

> **Note:** Numbers below are **discrete-event simulations** using measured PR #12 per-test durations, **NOT** measured wall-clock runs of `perf/scheduler`. Fixed-cost scaling holds test durations constant (ignoring contention changes).

### Out-of-Sample History (`batch2_after.json`, 95 runs)

| Run (History Source) | Measured Wall | Sim `current` (Lex) | Tail Waste | Sim `proj-LPT` | Sim `global-LPT` | Δ vs `current` |
|---|---:|---:|---:|---:|---:|---:|
| `w3-r2` (`w3-r1`) | 60.89s | 59.34s | 0.97s | 58.52s (`-0.82s`) | 58.39s | `-0.95s` (`-1.6%`) |
| `w3-r3` (`w3-r2`) | 60.51s | 58.91s | 0.78s | 58.17s (`-0.74s`) | 58.15s | `-0.76s` (`-1.3%`) |
| `w6-r2` (`w6-r1`) | 40.45s | 38.72s | 2.47s | 36.42s (`-2.29s`) | 36.34s | `-2.38s` (`-6.1%`) |
| `w6-r3` (`w6-r2`) | 40.54s | 38.73s | 1.85s | 36.96s (`-1.77s`) | 37.10s | `-1.63s` (`-4.2%`) |
| `w8-r1` (`w3-r1`) | 38.05s | 36.05s | 2.38s | 34.57s (`-1.47s`) | 34.42s | `-1.62s` (`-4.5%`) |
| `w8-r2` (`w8-r1`) | 37.79s | 35.84s | 2.40s | 33.59s (`-2.25s`) | 33.58s | `-2.25s` (`-6.3%`) |
| `w8-r3` (`w8-r2`) | 37.65s | 35.69s | 1.95s | 33.94s (`-1.74s`) | 33.90s | `-1.79s` (`-5.0%`) |

### Scaling Across Worker Counts (Fixed-Cost Model, `w8-r2` durs, `w8-r1` history)

| Workers | Lower Bound `max(sum/w, max)` | Sim `current` | Sim `proj-LPT` | Sim `global-LPT` | Δ `global-LPT` | Oracle LPT |
|---:|---:|---:|---:|---:|---:|---:|
| 3 | 89.16s | 90.37s | 89.36s (`-1.01s`) | 89.29s | `-1.08s` (`-1.2%`) | 89.31s |
| 6 | 44.58s | 47.17s | 44.85s (`-2.32s`) | 44.80s | `-2.37s` (`-5.0%`) | 44.66s |
| 8 | 33.44s | 35.84s | 33.59s (`-2.25s`) | 33.58s | `-2.25s` (`-6.3%`) | 33.57s |
| 10 | 26.75s | 29.60s | 26.98s (`-2.62s`) | 26.95s | `-2.66s` (`-9.0%`) | 26.95s |
| 12 | 22.29s | 25.36s | 22.60s (`-2.77s`) | 22.46s | `-2.91s` (`-11.5%`) | 22.45s |
| 16 | 16.72s | 19.83s | 17.04s (`-2.79s`) | 16.98s | `-2.85s` (`-14.4%`) | 16.84s |
| 24 | 11.14s | 14.31s | 13.25s (`-1.06s`) | **11.49s** | **`-2.83s` (`-19.7%`)** | 11.39s |
| 32 | 8.52s | 11.50s | 11.33s (`-0.17s`) | **8.74s** | **`-2.76s` (`-24.0%`)** | 8.61s |
| 48 | 8.52s | 9.05s | 8.71s (`-0.35s`) | 8.52s | `-0.53s` (`-5.9%`) | 8.52s |

*(I/O overlap: because LPT naturally starts the 20 3s-polling AI-reply tests first alongside CPU-bound tests, their 3s timer waits overlap with early/mid-run CPU work instead of extending the tail.)*

## Implemented Changes (`perf/scheduler`)

1. **`src/backend.rs`:**
   - Zero-pad generated `case-{i:0width}.spec.ts` filenames when `tests.len() > 10` (preserves `case-0.spec.ts` for suites `<= 10`).
   - Add `schedule_key(project, source_file, title)` (64-bit FNV-1a hex16 — zero plaintext titles/paths/secrets persisted).
   - Add `generate_schedule(dir, ir, reporter_path, mode, history)` supporting `legacy`, `proj-lpt`, and `global-lpt`:
     - **`global-lpt`** emits a single Playwright project (`pinball-scheduled`) with **one tiny file per execution** (`s-{rank:0width}.spec.ts`, ~53 KB each, matching `legacy` layout), passing explicit `project: { name, use }` + `pinball-environment` / `pinball-schedule-key` annotations directly on flat `test(...)` declarations (no `test.describe` wrappers).
     - **`proj-lpt`** preserves multi-project config and emits **one tiny file per execution per project** (`p{pidx}-s-{rank:0width}.spec.ts`).
     - Unseen tests in a partially warm suite receive the **p75** duration of known tests (prevents slow new tests from sinking to the tail).
     - Reuses existing `groups()` codegen so wave optimizations compose cleanly.
2. **`src/main.rs`:**
   - `execute()` reads optional `.pinball/durations.json` and emits scheduled config inside `run_dir` (keeping `pinball compile` 100% deterministic & byte-identical!).
   - Controlled by `PINBALL_SCHEDULER=legacy|proj-lpt|global-lpt` (default `global-lpt`; automatically falls back to `legacy` if user passes `--project`).
   - Sets `PINBALL_DURATION_HISTORY` and logs `scheduler` + `history_entries` in `cli.playwright_exec` trace args.
3. **`runtime/index.ts`:**
   - Optional `options.project?: Data` on `physicalBranches()` (`const project = options.project ?? test.info().project;`).
   - `currentTestArgs()` and `Reporter.onTestEnd()` honor `pinball-environment` annotation fallback.
   - `Reporter.onEnd()` atomically writes hashed `passed` test durations (EWMA `0.7 * new + 0.3 * old`, `0o600`, temp + `renameSync`) to `PINBALL_DURATION_HISTORY`, capped at 5,000 entries.

## Initial Measurement Catch (`84b9852` / `329ec08` — Monolithic Spec File Regression)

First physical Matrix F probe (`#40`, `@benchmark`, `emilia-wt-perf`, `w=8`, 95/95 passed, `durations.json` verified `0o600` with 95 hex16 keys):
- `legacy` (56 files, ~53 KB avg, `2.97 MB` total): **`34.90s`** (`med=2,124ms`, `0.0 MiB` swap)
- `proj-lpt` (2 monolithic files: ~3.0 MB / 56 tests + ~2.1 MB / 39 tests): **`87.85–90.74s`** (`med=1,520–1,605ms`, `~1.57s/test × 56`)
- `global-lpt` (1 monolithic file: ~5.1 MB / 95 tests): **`152.15–157.67s`** (`med=2,425–2,631ms`, `~1.62s/test × 95`)

**Root cause:** Packing all tests into 1–2 multi-MB `.spec.ts` files (`3.0–5.1 MB` in a fresh `run_dir` nonce path) stalled Playwright workers between jobs (`9.4s` idle gap observed on worker 2 between `worker.dispose` at `6.13s` and next `worker.spawn` at `15.56s`) due to monolithic Babel transform + `sourceMapSupport.retrieveSourceMap` / `mapSourcePosition` (`playwright/lib/common/index.js:90–108, 1233–1245`, invoked via `captureRawStack` on every `test.step()`). Notice `87.85 / 153.63 = 0.572 ≈ 56 / 95 = 0.589` and `proj-lpt` median test duration (`1,520ms`) was actually *lower* than `legacy` (`2,124ms`).

**Fix:** Split both `global-lpt` (`s-{rank:0width}.spec.ts`) and `proj-lpt` (`p{pidx}-s-{rank:0width}.spec.ts`) into **one ~53 KB file per execution** (matching `legacy` file granularity) while preserving zero-padded LPT ordering and the single `pinball-scheduled` project. Re-measurement queued for `@benchmark` after verification.

## Correctness & Isolation Guarantees

- **Zero snapshot key changes:** `snapshotEntries` receives the exact same `project.name` and `project.use` via `options.project`, so device-isolated snapshot keys stay bit-for-bit identical.
- **Zero shared mutable test state:** Every test runs in its own disposable QEMU VM clone with CDP close + mock scope reset + leaf `SIGKILL` disposal.
- **Zero redaction/privacy leaks:** `.pinball/durations.json` stores only 16-hex-char FNV-1a hashes, integer milliseconds, and run counts.
- **Deferred (future work):** Cold-run topological DAG wave pre-materialization (`simulate` lower bound at `w=3`: `23.5–24.0s` vs `61s` worst-case serialized) — left out of this PR to keep scope focused and measurable.

## Physical Measurement Plan (Pending `@benchmark`, Matrix F)

Compare `PINBALL_SCHEDULER=legacy` vs `proj-lpt` vs `global-lpt` (warmed `.pinball/durations.json`, interleaved `5+` warm runs at `w=8`, plus trace verifying `qemu.worker_init: 8` instead of `16`, exact 95/95 pass parity across devices, and tail-waste reduction).
