# Experiment 004: Guest RAM Sizing & Concurrency Scaling

- **Status:** Complete
- **Scripts:** [perf/scripts/concurrency_sweep.py](../scripts/concurrency_sweep.py), [perf/scripts/vm_sizing.py](../scripts/vm_sizing.py)
- **Raw data:** [concurrency_sweep.json](../runs/2026-12-29-macos-m4-24gb-emilia/concurrency_sweep.json), [vm_sizing.json](../runs/2026-12-29-macos-m4-24gb-emilia/vm_sizing.json)

## Concurrency Sweep (Pre-Batch-1, Emilia 95 runs, `memory_mib=2048, cpus=2`)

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

*(Post-Batch-2 confirmed the same peak at `w=8`: **`37.79s`**, `w=6`: `40.45s`, `w=3`: `60.89s`, `0` swap.)*

## Smaller Guest RAM Test (4-file Desktop Chrome subset, 12 tests)

- `2048 MiB, 2 vCPU`: cold `c=4`: **`43.61s (12/12)`**, warm `c=4`: `27.13s (12/12)`, warm `c=8`: `26.83s (12/12)`.
- `1536 MiB, 2 vCPU`: cold `c=4`: **`462.84s (1/12)`** — timed out under Chromium + Wrangler/workerd + 3 Workers.

## Verdict

- **`memory_mib = 2048`** is the safe minimum for Chromium + Wrangler/workerd guests (and costs only **`228–234 MB` physical footprint** per restored VM on macOS `mmap-v2`).
- **`max_concurrent = 8`** is the sweet spot on a 10-core M4 (`0.0 MiB` swap). Higher-core machines (M5 Max 128 GiB, AWS KVM) should re-run `concurrency_sweep.py` to find their own knee (CLI cap raised from `5` to `32`).
