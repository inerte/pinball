# Matrix E3: `cpus=1` vs `cpus=2` Sweep on `B+E1` — Emilia 56/95

- **Date:** 2026-12-30 (**0.0 MiB swap delta across all 16 runs**)
- **Base:** `B+E1` (`ec55405` = `6d89217` + `4d86b96`, `memory_mib=2048`)
- **Pass rate:** `1,520/1,520` passed (16 runs × 95), 0 failures, 0 flakes.

## Results

| Config | n | Cold (s) | Warm Min (s) | Warm Med (s) | Warm Mean (s) | Warm Max (s) | Tests/s | RSS Max (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`cpus=2`, `w=8`** | 5 | 106.78 (E1) | 34.07 | **34.40** | 34.61 | 35.70 | **2.76** | 6,958 |
| `cpus=1`, `w=8` | 5 | 137.30 | 37.27 | 37.85 | 37.80 | 38.45 | 2.51 | 7,503 |
| `cpus=1`, `w=10` | 3 | — | 35.73 | 36.09 | 48.18 | 72.73 | 2.63 | 8,322 |

Per-round interleaved pairs (`w=8`):
- r1: `c2=35.70s` vs `c1=38.45s` (`+2.75s`)
- r2: `c1=37.27s` vs `c2=34.40s` (`+2.87s`)
- r3: `c2=34.07s` vs `c1=37.49s` (`+3.42s`)
- r4: `c1=37.94s` vs `c2=34.40s` (`+3.54s`)
- r5: `c2=34.50s` vs `c1=37.85s` (`+3.35s`)

## Verdict (Dead End — Keep `cpus=2`)

Hypothesis rejected cleanly in every single interleaved round: `cpus=1` is **`+10.0%` slower at `w=8` (`+3.45s` med)**, **`+28.6%` slower on cold build (`137.30s` vs `106.78s`)**, and even `cpus=1, w=10` (10 vCPUs on 10 cores) is slower (`36.09s` med, with a `72.73s` outlier at `p95=30.5s` and `8.32 GiB` peak RSS) than `cpus=2, w=8` (`34.40s`). Chromium + Wrangler/workerd inside each guest genuinely benefit from the 2nd vCPU.
