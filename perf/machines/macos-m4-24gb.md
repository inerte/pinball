# Machine Profile: `macos-m4-24gb`

| Field | Value |
|---|---|
| Hardware | Mac mini M4 (`Apple M4`, 10 cores: 4P + 6E) |
| Memory | 24 GiB unified RAM |
| Storage | Internal NVMe SSD, APFS |
| OS | macOS 27.2.1 (`26B131`), `arm64` |
| Hypervisor | QEMU `11.2.0` (`-accel hvf -cpu host -machine virt-11.2,gic-version=3`) |
| Snapshot format | `mmap-v2` (`memory-backend-file` + `x-ignore-shared`, APFS `cp -c` CoW) |

## Recommended Configuration (Emilia Guest: Chromium + Wrangler/workerd)

```toml
[environment.qemu]
memory_mib = 2048
cpus = 2
max_concurrent = 8
max_cache_gib = 40
```

- **Optimal concurrency & vCPU:** `cpus = 2, w = 8` (**`33.02s` warm median / `2.88 tests/s` / `107.62s` cold** on consolidated `main` `c59231d`, `0` retries, `0.0 MiB` swap; `34.78s` on `cee027a` in the same window). `cpus = 1` regresses **+10.0%** at `w = 8` (`37.85s` vs `34.40s`, cold `+30.5s`) and even `cpus = 1, w = 10` (`36.09s` med) trails `cpus = 2, w = 8`. Keep `PINBALL_SCHEDULER=legacy` (zero-padded filenames) as the default on `w = 8` — Matrix F v2 proved `global-lpt` inflates cumulative `test.total` by `+25.2s` (`+4.94s` wall).
- **Physical memory per guest:** `228 MB` before browser interaction, `234 MB` after (`footprint <pid>`). `ps` RSS reports ~`510 MiB` because it double-counts shared `ram.bin` pages.
- **APFS disk accounting note:** 18 snapshots show `39.28 GiB` conservative `allocated_bytes` (each `ram.bin` appears 2.0 GiB), while actual physical APFS delta is ~6–7 GiB due to CoW extent sharing. Keeping `~50+ GiB` free disk prevents page-cache throttling (`B` shifted from `38.02s` at `38 GiB` free to `33.67–33.90s` at `56–66 GiB` free).

## Recorded Runs

- [2026-12-29-macos-m4-24gb-emilia](../runs/2026-12-29-macos-m4-24gb-emilia/report.md)
- [2026-12-30-macos-m4-24gb-emilia-baseline-a](../runs/2026-12-30-macos-m4-24gb-emilia-baseline-a/report.md)
- [2026-12-30-macos-m4-24gb-emilia-matrix-g](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-g/report.md) (see [Experiment 018](../experiments/018-matrix-b-through-h-comparison.md) for Matrices B–H)
- [2026-12-30-macos-m4-24gb-emilia-integrated-main](../runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md) (consolidated `main` `91217fd` vs `cee027a`, [Experiment 019](../experiments/019-integrated-main-baseline.md); daytime `~3.8c` background host load disclosed)
- [2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent](../runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md) (**authoritative quiescent baseline**: `main` `c59231d` **`33.02s`** vs `cee027a` `34.78s`, 5/5 rounds, 0 retries)
- [2026-12-30-macos-m4-24gb-emilia-concurrent-assertions](../runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/report.md) (PR #20 default concurrent assertions vs `main` `e18f922` on migrated suite: **`32.48s`** vs `34.34s` med, 5/5 rounds, `step.verify` `-40.0%` med, [Experiment 007](../experiments/007-assertion-concurrency-and-batching.md))
- [2026-12-30-macos-m4-24gb-emilia-concurrent-restore](../runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md) (`perf/concurrent-restore` vs `main` `8d72efd`, 4-way interleaved incl. `/auth/session`: **`32.89s`** vs `35.66s` med, 5/5 rounds, `snapshot.restore` p50 `871.9→402.8ms`, retries `38→0`, [Experiment 020](../experiments/020-concurrent-snapshot-restore-and-readiness.md))
- [2026-12-30-macos-m4-24gb-emilia-managed-guest-eval](../runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md) (PR #25 & PR #26 rebuilt managed guest evaluation vs `main` `7bed027`: both closed without merging, `B` `1/5`, `C` `3/5` mixed, `D` `0/5` clean, [Experiment 021](../experiments/021-managed-guest-pr25-pr26-evaluation.md))
