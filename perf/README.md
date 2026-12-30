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
