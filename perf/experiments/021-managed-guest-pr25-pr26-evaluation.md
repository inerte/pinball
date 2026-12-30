# Experiment 021: Managed Guest Evaluation of Draft PRs #25 & #26

- **Date:** 2026-12-30
- **Machine:** `macos-m4-24gb` (Mac mini M4, 10c 4P+6E, 24 GiB unified RAM, APFS, macOS 27.2.1, QEMU 11.2.0 HVF)
- **Base commit:** `main` `7bed027` (post-PR #30 concurrent snapshot restoration)
- **Workload:** Emilia (`2659dc68`, **zero production code edits**), 56 scenarios, 95 executions (56 Desktop Chrome + 39 iPhone 15), `cpus = 2`, `memory_mib = 2048`, `w = 8`, `n = 5` interleaved warm rounds + `w = 3` cold + traced runs.
- **Run data:** [2026-12-30-macos-m4-24gb-emilia-managed-guest-eval](../runs/2026-12-30-macos-m4-24gb-emilia-managed-guest-eval/report.md)

## Rebuilt Managed Guest Images (SHA-256 Verified)

Every variant was tested against its **own rebuilt managed guest image** (`browser_version: 156.0.8078.159`), with `guest.json` input hashes verified against the variant source files before benchmarking:

| Variant | Change | `inputs.init` | `inputs["cdp-relay.py"]` |
|---|---|---|---|
| **A** (`main` `7bed027`) | Baseline | `7e543c3f3208` | `cb33d05b9e43` |
| **B** (PR #26) | `TCP_NODELAY` on both relay sockets + `allow_reuse_address = True` | `7e543c3f3208` | `50803bb9b15c` |
| **C** (PR #25 `/dev/shm` only) | Remove `--disable-dev-shm-usage` only | `4a9feaf57472` | `cb33d05b9e43` |
| **D** (PR #25 safe flags only) | Keep `--disable-dev-shm-usage`; add 9 safe background-service suppression flags | `30227ceca0fb` | `cb33d05b9e43` |
| **E** (`C + D`) | Built & verified (`init=2a831ad031a5`), not benchmarked because zero individual variants met the win bar | `2a831ad031a5` | `cb33d05b9e43` |

## Fidelity & Correctness Audits

### Excluded PR #25 Flags (Behavioral Fidelity)

Three flags from Draft PR #25 were **excluded** from Variant D because they alter observable application behavior in headless Chromium:

- `--disable-background-timer-throttling` — disables JS timer clamping in background tabs.
- `--disable-renderer-backgrounding` — prevents Chromium from lowering priority of background renderers.
- `--disable-backgrounding-occluded-windows` — alters background/occlusion visibility scheduling.

The 9 retained safe background-service suppression flags in Variant D were:
`--no-default-browser-check --disable-extensions --disable-default-apps --disable-sync --disable-translate --disable-component-update --disable-breakpad --metrics-recording-only --disable-features=Translate,OptimizationHints,MediaRouter`.

### Independent `allow_reuse_address = True` Audit (PR #26)

`ThreadedRelay.allow_reuse_address = True` sets `SO_REUSEADDR` on the listening socket. It is harmless socket-bind hygiene for restartable test harnesses, **not** a performance optimization. Inside Pinball's managed guest lifecycle, `cdp-relay.py` starts once per VM boot in a fresh network namespace and never restarts, so `allow_reuse_address = True` is unnecessary.

PR #26's source-code regex test (`validation/cdp-relay.test.mjs`) was replaced with a real behavioral subprocess integration test (`validation/physical/cdp-relay-test.py`) covering HTTP request/response forwarding, multi-frame streaming, concurrent client isolation, client EOF propagation, and backend EOF propagation.

## Pairwise Interleaved Benchmark Results (`w = 8`, `n = 5`)

### Wall-Clock & Cold Builds

| Pair | Variant | Cold `w = 3` (`created = 18`) | Warm Min | Warm Med | Warm Mean | Warm P95 | Warm Max | Tests/s | Paired Wins vs A | Pass Rate |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1 (AB)** | A (`main`) | **103.12s** | 34.08s | **35.29s** | 35.41s | 37.19s | 37.64s | 2.69/s | — | 100% |
| **1 (AB)** | **B (PR #26)** | 104.14s (`+1.02s`) | 34.38s | 36.40s (`+3.1%`) | 36.87s | 39.33s | 39.82s | 2.61/s | **1/5** | 100% |
| **2 (AC)** | A (`main`) | — (warm) | 33.54s | 33.80s | 34.09s | 34.87s | 34.96s | 2.81/s | — | 100% |
| **2 (AC)** | **C (`/dev/shm`)** | 109.12s (`+6.00s` vs Pair 1 A) | 32.67s | 33.35s (`-1.3%`) | 33.34s (`-2.2%`) | 33.89s | 33.92s | 2.85/s | **3/5** | 100% |
| **3 (AD, noisy*)** | A (`main`) | — (warm) | 36.50s | 52.55s | 48.07s | 54.04s | 54.17s | 1.81/s | — | 94/95 on r3 |
| **3 (AD, noisy*)** | D (safe flags) | 109.49s (`+6.37s` vs Pair 1 A) | 41.78s | 49.03s | 47.26s | 50.96s | 51.42s | 1.94/s | 5/5* | 100% |
| **3 (AD, clean)** | A (`main`) | — (warm) | 34.36s | **36.35s** | 37.51s | 43.03s | 44.60s | 2.61/s | — | 100% |
| **3 (AD, clean)** | **D (safe flags)** | — (warm) | 35.25s | 37.08s (`+2.0%`) | 38.68s (`+3.1%`) | 44.40s | 45.98s | 2.56/s | **0/5** | 100% |

*Pair 3 first run (`guest-ad`) experienced heavy background host Chrome CPU (`658–721%` total tracked CPU, Chrome + 2 helpers at `124%` CPU) and `35 GiB` free disk; `A-w8-warm-r3` failed `1/95` (`Add a memory during onboarding`, `10830ms` timeout). The uncontaminated re-run (`guest-ad-clean`) completely reversed D's result (`0/5` wins).

### Snapshot Sizes, Host CPU, Memory, Disk I/O & Retries

| Variant (18 snaps) | `ram.bin` Total | `disk.qcow2` Total | APFS `du` | `qemu_cpu` Avg (Max) | `qemu_rss` Avg (Max) | `mem_free` Min | Disk I/O Avg (P95) | IOPS Avg | Retries / OOM / Crashes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| A (Pair 1) | 36.00 GiB | 818.62 MiB | 36.62 GiB | 309.5% (676.2%) | 4217 MiB (6603) | 51% | 562.9 (1151.1) MB/s | 21,543 | `0 / 0 / 0` |
| **B (Pair 1)** | 36.00 GiB | 775.19 MiB | — | 319.6% (674.5%) | 4281 MiB (6789) | 51% | 568.7 (1178.2) MB/s | 22,910 | `0 / 0 / 0` |
| A (Pair 2) | 36.00 GiB | 818.62 MiB | 36.62 GiB | 320.9% (725.8%) | 4084 MiB (6490) | 51% | 581.0 (1184.1) MB/s | 22,740 | `0 / 0 / 0` |
| **C (Pair 2)** | 36.00 GiB | **781.81 MiB (`-4.5%`)** | 36.60 GiB | 326.9% (680.4%) | 4074 MiB (5983) | 51% | 584.3 (1192.3) MB/s | 23,758 | `0 / 0 / 0` |
| **D (Pair 3 noisy)** | 36.00 GiB | **763.88 MiB (`-6.7%`)** | 36.54 GiB | 334.1% (663.3%) | 3867 MiB (6801) | 42% | 596.6 (1051.3) MB/s | 24,815 | `0 / 0 / 0` |

### Traced `w = 8` Latency Spans (p50 / p95 / p99 in ms, `n = 95` restores)

| Pair / Variant (wall) | `snapshot.restore` | `cdp.version_check` | `cdp.connect` | `cdp.emulate_device` | `step.mutate` | `step.observe` | `step.verify` | `test.total` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| AB / A (`33.93s`) | `325.7 / 1793.5 / 2923.7` | `30.2 / 570.8 / 678.0` | `63.4 / 505.9 / 565.6` | `43.3 / 227.1 / 334.6` | `92.8 / 489.0 / 930.5` | `63.2 / 266.8 / 2407.1` | `69.3 / 1765.8 / 3420.7` | `2166.6 / 5187.8 / 7032.2` |
| AB / B (`42.63s`*) | `569.1 / 2790.6 / 3808.1` | `60.2 / 663.8 / 992.5` | `80.7 / 615.2 / 765.6` | `60.5 / 329.8 / 568.5` | `106.4 / 728.2 / 1324.3` | `69.1 / 435.6 / 2809.1` | `92.2 / 2250.5 / 3676.4` | `3234.3 / 7281.7 / 8449.8` |
| AC / A (`35.08s`) | `365.8 / 1888.9 / 3426.1` | `39.2 / 476.2 / 779.5` | `65.4 / 439.5 / 748.8` | `49.0 / 263.6 / 399.9` | `88.7 / 554.8 / 953.0` | `68.8 / 299.9 / 2491.4` | `74.9 / 1815.3 / 3588.7` | `2480.6 / 5576.4 / 6645.9` |
| AC / C (`37.39s`) | `378.6 / 2609.7 / 2988.6` | `37.5 / 616.6 / 851.5` | `60.4 / 808.0 / 1129.4` | `50.1 / 275.7 / 376.8` | `96.4 / 544.3 / 1021.9` | `73.2 / 354.3 / 2717.7` | `86.1 / 2406.2 / 3496.1` | `2536.2 / 6054.8 / 8161.9` |
| AD-clean / A (`50.74s`**) | `752.9 / 2929.9 / 4077.5` | `112.0 / 720.0 / 913.5` | `133.8 / 734.6 / 859.6` | `79.5 / 390.4 / 554.6` | `120.5 / 937.7 / 2256.7` | `85.6 / 476.8 / 2815.6` | `98.3 / 2339.7 / 3705.8` | `3196.4 / 8518.1 / 9658.1` |
| AD-clean / D (`43.88s`**) | `541.0 / 2280.0 / 3121.7` | `56.0 / 615.1 / 732.6` | `96.5 / 558.5 / 764.0` | `76.9 / 334.9 / 530.4` | `133.4 / 671.8 / 1177.0` | `96.6 / 405.2 / 2511.2` | `119.8 / 2269.9 / 3443.9` | `3087.7 / 6491.3 / 8225.7` |

*Chrome Helper spiked to `138.9%` CPU near the end of `B-w8-trace`.
**macOS `installd`/`fseventsd` spiked near the end of `guest-ad-clean` (`r5` and traced runs).

## Final Disposition

- **PR #26 (Variant B): Closed without merging.** No warm (`1/5` wins, `+3.1%` med) or cold (`+1.02s`) gain. `allow_reuse_address` is unnecessary for single-boot guest lifetime. Behavioral test `validation/physical/cdp-relay-test.py` replaces PR #26's regex test.
- **PR #25 (Variants C & D): Closed without merging.**
  - Variant C (`/dev/shm` only) was mixed/inconclusive (`-1.3%` med, `-2.2%` mean, `3/5` wins, `-4.5%` `disk.qcow2`, but `+6.00s` cold, `+2.31s` trace, and no disk I/O reduction).
  - Variant D (safe background-service suppression flags) lost `0/5` paired rounds (`+2.0%` med, `+3.1%` mean, `+6.37s` cold) in the clean re-run.
- **Variant E (`C + D`):** Built & SHA-256 verified, then discarded without benchmarking after clean D lost `0/5` (and host `ffmpeg` started at `801%` CPU).
- **Integrated `main` baseline remains `7bed027` (post-PR #30):** `33.80s` warm med (`2.81 tests/s`) in clean Pair 2, `103.12s` cold `w=3`, `0` retries, `100%` pass rate.
