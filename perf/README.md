# Pinball Performance Archive

Long-term, cross-machine home for Pinball performance measurements, machine profiles, experiments (both wins and dead ends), runnable harness scripts, and the prioritized roadmap.

- **Roadmap & 10-second model:** [ROADMAP.md](ROADMAP.md)
- **Machine profiles:** [machines/](machines/) (`macos-m4-24gb`, `gha-ubuntu-latest-kvm`)
- **Experiments:** [experiments/](experiments/)
- **Run records:** [runs/](runs/) (`summary.json` + `report.md` + compact metrics)
- **Runnable scripts:** [scripts/](scripts/)
- **Compiler micro-benchmarks:** [docs/performance.md](../docs/performance.md)

## Leaderboard

Generated automatically from `perf/runs/*/summary.json` by `python3 perf/scripts/leaderboard.py --update`.

<!-- LEADERBOARD:START -->
| Run | Machine | Hypervisor / Format | Workload | Config | Cold | Warm Med | Tests/s | VM Ready | Pass Rate |
|---|---|---|---|---|---:|---:|---:|---:|---:|
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-g/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix G vs B: B 6d89217 (w=8, n=5)` | — | **33.67s** | 2.82/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-g/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix G vs B: B+C+D1+E1+H (w=8, n=5)` | 104.34s | **33.10s** | 2.87/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-f-v2/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix F v2: legacy zero-pad (w=8, n=5)` | 103.78s | **32.01s** | 2.97/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-f-v2/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix F v2: proj-lpt split (w=8, n=5)` | — | **33.35s** | 2.85/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-f-v2/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix F v2: global-lpt split (w=8, n=5)` | — | **36.95s** | 2.57/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-e3/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix E3: B+E1 cpus=2 (w=8, n=5)` | — | **34.40s** | 2.76/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-e3/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix E3: B+E1 cpus=1 (w=8, n=5)` | 137.30s | **37.85s** | 2.51/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-e3/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix E3: B+E1 cpus=1 (w=10, n=3)` | — | **36.09s** | 2.63/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-e1/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix E1 vs B: B 6d89217 (w=8, n=5)` | — | **33.90s** | 2.80/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-e1/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix E1 vs B: B+E1 4d86b96 (w=8, n=5)` | 106.78s | **33.86s** | 2.81/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-d1/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix D1 vs B: B 6d89217 (w=8, n=5)` | — | **38.17s** | 2.49/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-d1/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix D1 vs B: B+D1 40db5dc (w=8, n=5)` | 124.69s | **40.32s** | 2.36/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-c/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix C vs B: B 6d89217 (w=8, n=5)` | — | **38.02s** | 2.50/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-c/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix C vs B: B+C 98d5e81 (w=8, n=5)` | 115.35s | **38.87s** | 2.44/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-b/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix B vs A: A cee027a (w=8, n=5)*` | — | **38.16s** | 2.49/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-matrix-b/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix B vs A: B 6d89217 (w=8, n=5)*` | 151.78s | **40.65s** | 2.34/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #26 eval Pair 1: A main 7bed027 (w=8, n=5)` | 103.12s | **35.29s** | 2.69/s | 325.7ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #26 eval Pair 1: B TCP_NODELAY+SO_REUSEADDR (closed, w=8, n=5)` | 104.14s | **36.40s** | 2.61/s | 569.1ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #25 eval Pair 2: A main 7bed027 (w=8, n=5)` | — | **33.80s** | 2.81/s | 365.8ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #25 eval Pair 2: C /dev/shm only (closed, w=8, n=5)` | 109.12s | **33.35s** | 2.85/s | 378.6ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #25 eval Pair 3 clean: A main 7bed027 (w=8, n=5)` | — | **36.35s** | 2.61/s | 752.9ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `PR #25 eval Pair 3 clean: D safe flags only (closed, w=8, n=5)` | 109.49s | **37.08s** | 2.56/s | 541.0ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a (quiescent): prev cee027a (w=8, n=5)` | 111.16s | **34.78s** | 2.73/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a (quiescent): main c59231d (w=3, n=2)` | 107.62s | **59.95s** | 1.58/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a (quiescent): main c59231d (w=8, n=5)` | 107.62s | **33.02s** | 2.88/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a: prev cee027a (w=8, n=5, ~3.8c BG load)` | 151.16s | **53.20s** | 1.79/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a: main 91217fd (w=3, n=2, ~3.8c BG load)` | 160.94s | **76.79s** | 1.24/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Consolidated main vs cee027a: main 91217fd (w=8, n=5, ~3.8c BG load)` | 160.94s | **53.02s** | 1.79/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent restore 4-way: main 8d72efd + /signin (w=8, n=5)` | — | **35.66s** | 2.66/s | 871.9ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent restore 4-way: conc + /signin (w=8, n=5)` | — | **32.89s** | 2.89/s | 402.8ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent restore 4-way: main 8d72efd + /auth/session (w=8, n=5)` | — | **35.45s** | 2.68/s | 517.1ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent restore 4-way: conc + /auth/session (w=8, n=5)` | — | **35.01s** | 2.71/s | 406.2ms | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent assertions vs main (migrated suite): main e18f922 (w=8, n=5)` | 103.02s | **34.34s** | 2.77/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Concurrent assertions vs main (migrated suite): perf/assertions (w=8, n=5)` | 101.95s | **32.48s** | 2.92/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-baseline-a/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix A: cee027a (w=3)` | 113.80s | **64.06s** | 1.48/s | — | 95/95 |
| [2026-12-30](runs/2026-12-30-macos-m4-24gb-emilia-baseline-a/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `Matrix A: cee027a (w=8, n=5)` | — | **40.63s** | 2.34/s | — | 95/95 |
| [2026-12-29](runs/2026-12-29-macos-m4-24gb-emilia/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `baseline (w=3)` | 192.95s | **115.39s** | 0.82/s | 144.7ms | 95/95 |
| [2026-12-29](runs/2026-12-29-macos-m4-24gb-emilia/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `batch1 (w=8)` | 131.95s | **44.07s** | 2.16/s | 81.0ms | 95/95 |
| [2026-12-29](runs/2026-12-29-macos-m4-24gb-emilia/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `batch2 (w=3)` | 112.62s | **60.89s** | 1.56/s | 81.0ms | 95/95 |
| [2026-12-29](runs/2026-12-29-macos-m4-24gb-emilia/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `batch2 (w=6)` | — | **40.45s** | 2.35/s | 81.0ms | 95/95 |
| [2026-12-29](runs/2026-12-29-macos-m4-24gb-emilia/report.md) | [Mac mini M4 (10c, 24 GiB)](machines/macos-m4-24gb.md) | QEMU 11.2.0 HVF (`mmap-v2`) | emilia (56/95) | `batch2 (w=8)` | — | **37.79s** | 2.51/s | 81.0ms | 95/95 |
<!-- LEADERBOARD:END -->

## Directory Conventions

| Path | Tracked in git? | Purpose |
|---|---|---|
| `perf/README.md` | Yes | Entry point, leaderboard, how to benchmark a new machine |
| `perf/ROADMAP.md` | Yes | Ranked Completed / Next / Future optimization plan |
| `perf/machines/<machine-id>.md` | Yes | Hardware, OS, hypervisor, storage, optimal `pinball.toml` knobs |
| `perf/experiments/NNN-<slug>.md` | Yes | Hypothesis → measurement → verdict (keep dead ends!) |
| `perf/runs/YYYY-MM-DD-<machine-id>-<workload>/` | Yes | Compact JSON metrics + `summary.json` (schema v1) + `report.md` |
| `perf/scripts/` | Yes | Portable Python/Node benchmark & trace-analysis harness |
| `perf/artifacts/` | **No** (gitignored) | Large raw Chrome traces (`trace-*.json`) and SVG Gantt timelines |

## How to Benchmark a New Machine (macOS / Linux / CI / AWS)

Set `PINBALL_BENCH_PROJECT` to the target app's Pinball directory (e.g. `path/to/emilia/pinball`), build a release CLI, and run any script from the Pinball repo root:

```sh
cargo build --release --locked
node runtime/scripts/build.mjs

export PINBALL_BENCH_PROJECT=/path/to/app/pinball
RUN_ID="$(date -u +%Y-%m-%d)-<machine-id>-<workload>"
OUT_DIR="perf/runs/${RUN_ID}"
mkdir -p "$OUT_DIR" "perf/artifacts/${RUN_ID}"

# 1. Cold + warm baseline (use --cold-first when starting from an empty cache)
python3 perf/scripts/baseline.py --project "$PINBALL_BENCH_PROJECT" --warm-runs 3 --out "${OUT_DIR}/baseline.json"

# 2. Full-pipeline trace (zero overhead when PINBALL_TRACE_DIR is unset)
PINBALL_TRACE_DIR="/tmp/pb-trace" target/release/pinball run --root "$PINBALL_BENCH_PROJECT" --json >/dev/null
python3 perf/scripts/analyze_trace.py /tmp/pb-trace \
  --summary "${OUT_DIR}/trace-warm-summary.json" \
  --chrome-trace "perf/artifacts/${RUN_ID}/trace-warm.json" \
  --svg "perf/artifacts/${RUN_ID}/timeline-warm.svg"

# 3. Infrastructure microbenchmarks (A: restore+discard, B: restore+CDP+assert, C: vs handwritten)
python3 perf/scripts/microbench.py --project "$PINBALL_BENCH_PROJECT" --samples 15 --out "${OUT_DIR}/microbench.json"
python3 perf/scripts/microbench_c.py --project "$PINBALL_BENCH_PROJECT" --samples 5 --out "${OUT_DIR}/microbench_c.json"

# 4. Concurrency scaling sweep (reuses warm cache; restores pinball.toml in finally)
python3 perf/scripts/concurrency_sweep.py --project "$PINBALL_BENCH_PROJECT" --workers 1 2 3 4 5 6 8 --out "${OUT_DIR}/concurrency_sweep.json"
```

Then:
1. Add or update `perf/machines/<machine-id>.md`.
2. Add `${OUT_DIR}/summary.json` (copy `schema: 1` from [runs/2026-12-29-macos-m4-24gb-emilia/summary.json](runs/2026-12-29-macos-m4-24gb-emilia/summary.json)) and `${OUT_DIR}/report.md`.
3. Regenerate and verify the leaderboard:
   ```sh
   python3 perf/scripts/leaderboard.py --update
   python3 perf/scripts/leaderboard.py --check
   ```

> **Tip:** Never commit `perf/artifacts/` (multi-MB traces/SVGs) — keep `perf/runs/<id>/` under ~1.5 MB of compact JSON summaries and Markdown.
