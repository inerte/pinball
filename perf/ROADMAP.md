# Pinball Performance Roadmap

Living prioritized list of optimizations anchored to measured data in [runs/](runs/) and [experiments/](experiments/).

## Consolidated `main` (`c59231d`) Authoritative Baseline

See [Experiment 019](experiments/019-integrated-main-baseline.md) and [quiescent run report](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md) (`1,520/1,520` passed, 0 failures, 0 flakes; `main` won **5/5** interleaved `w=8` rounds):

- **`prev` (`cee027a`, `w=8`, `n=5`):** `34.78s` med (`33.99–37.29s`, cold `w=3` `111.16s`, `32` reconnect retries).
- **`main` (`c59231d`, `w=8`, `n=5`):** **`33.02s` med** (`32.71–33.80s`, `2.88 tests/s`, **`-1.76s` / `-5.1%`**, `3.49×` faster than original `115.39s` baseline, cold `w=3` **`107.62s`**, warm `w=3` **`59.95s`** med, **`0` reconnect retries**).
- Traced `w=8`: `reconnect.retry_sleep` **`32 → 0`**, `cdp.connect` **`-90.6%` tot**, `cdp.version_check` **`-58.6%` tot**, `qemu.create_overlay` **`13.4×` med**, `browser.close` **`-52.5%` tot**, `snapshot.restore` **`-62.7%` tot** — while restoring `guest.ready_check` (`95/95`, `20.9s` tot).
- Earlier `~3.8c` BG3-contended stress run ([report](runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md)): `prev` `53.20s` vs `main` `53.02s` med (`1,520/1,520` passed).

## Completed & Measured (`perf/investigation`)

| Optimization | Measured Impact (Emilia 95 runs, Mac mini M4) | Details |
|---|---|---|
| `mock_server.py` `poll_interval=0.005` | `worker.dispose`: `49.9s` → `1.1s` (**45× faster**) | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Persistent locked `.verified/{key}.json` (incl. `disk.qcow2`) | `digest_ram` + `digest_disk`: `33.2s` → **`0ms` warm** | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Skip `ready_path` SSR on cached browser restores | `guest.ready_check`: `67.2s` (27 retries) → **`0ms` (0 retries)**; warm `w=8`: `44.07s` → **`37.79s`** | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Raise `max_concurrent` CLI cap (`5 → 32`) | Optimal on M4 24 GiB is `w=8` (`0` swap, `5.28 GiB` peak RSS) | [004](experiments/004-guest-ram-and-concurrency.md) |
| Persistent Python worker + QMP `MIGRATION` events + APFS `overlay-template.qcow2` + `SIGKILL` leaf disposal | `A_current` `174.2ms` → `A_fast_all` **`84.0ms`** (`load_state` `45.5ms` → `12.0ms`, `overlay` `12.2ms` → `3.0ms`) | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Cached `fingerprint()` file digests | CLI fingerprint: `951ms` → **`125–236ms`** warm | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |

## Completed & Measured (`perf/measurement` Experimental Matrices A–H)

> Note: Experimental Matrix G (`b14cbcf`) included deferred `cache.no-flush=on` and unmerged PR #20 concurrent assertions; it is **not** the final integrated `main`. See [018](experiments/018-matrix-b-through-h-comparison.md) for the exact consolidation disposition.

| Matrix / Optimization | Measured Impact (Same-Window Interleaved, `w=8`, Mac mini M4) | Status | Details |
|---|---|---|---|
| Matrix B (`6d89217`, `@correctness`) | Integrity `0ms` overhead; sequential `ready_path` `+27.6s` cum (1 retry vs 27 in Batch 1) | **Landed (PR #23)** | [018](experiments/018-matrix-b-through-h-comparison.md) |
| Matrix C (`98d5e81`, `@assertions`) | `step.verify` **`-6.6%` cum (`-18.9%` med)**, 0 flakes on 266 transitions; 1.5–26× synthetic | **Open (PR #20)** | [018](experiments/018-matrix-b-through-h-comparison.md) |
| Matrix D1 (`40db5dc`, `@cdp`) | `browser.close` **`-57%` cum**, `cdp.connect` **`-12%` cum**, `wsReused=True` 96/96 | **Landed (PR #24)** | [018](experiments/018-matrix-b-through-h-comparison.md) |
| Matrix E1 (`4d86b96`, `@virtualization`) | `qemu.create_overlay` **`5.51→0.27ms` (20.4× med)**, cold `106.78s` | **Landed w/o `no-flush` (PR #21)** | [018](experiments/018-matrix-b-through-h-comparison.md) |
| **Matrix G (`b14cbcf` = B+C+D1+E1+H)** | **`33.67s → 33.10s` med (`-0.57s`, 4/5 rounds)**; test med **`2021→1797ms` (`-11.1%`)**; cold `104.34s` | **Experimental only** | [018](experiments/018-matrix-b-through-h-comparison.md) |
| Matrix H (`ed0c6ba`, `@distributed`) | `--shard 1/2` (49/49) + `2/2` (46/46), 0 overlap, union 95/95 | **Landed (PR #22)** | [018](experiments/018-matrix-b-through-h-comparison.md) |

## Next High-ROI Pinball Wins

| Priority | Opportunity | Est. Impact | Complexity | Confidence |
|---:|---|---|---|---|
| 1 | **Validate Batch 2 / Matrix G on Linux KVM CI** (`.github/workflows/linux-kvm-bench.yml`) | Confirm Linux gains + update [machines/gha-ubuntu-latest-kvm.md](machines/gha-ubuntu-latest-kvm.md) | Low | High |
| 2 | **Benchmark on high-core hosts** (M5 Max 128 GiB, AWS KVM c7i/c8i) and revisit LPT (`c052cea`) at `w>=16` | Real data points for the ≤10s model | Low | High |

## Completed After Consolidation (`perf/concurrent-restore` & PR #20)

| Optimization | Measured Impact (Same-Window Interleaved, `w=8`, Mac mini M4) | Status | Details |
|---|---|---|---|
| **Default concurrent assertions (PR #20)** | Emilia **`34.34s → 32.48s` med (-5.4%, 5/5 rounds)**, `step.verify` **`-40.0%` med (`-23.5%` cum)**; synthetic `1..250`: **`6.58×` aggregate (`32.12×` HTTP `n=250`)**; dedupe deferred | **Landed (PR #20)** | [007](experiments/007-assertion-concurrency-and-batching.md) |
| **Concurrent snapshot restoration DAG (`perf/concurrent-restore`, PR #30)** | Emilia **`35.66s → 32.89s` med (-7.8%, 5/5 rounds)**, p95 **`44.45s → 33.28s`**, `snapshot.restore` **`871.9 → 402.8ms` p50 (`-62.0%` cum)**, retries **`38 → 0`**, overlap saved **`+177.1ms` p50 (`+342.6ms` mean)**; warm `w=3`: `68.94s → 57.75s` (`-16.2%`) | **Landed (PR #30, `7bed027`)** | [020](experiments/020-concurrent-snapshot-restore-and-readiness.md) |
| Emilia `restore_path = "/auth/session"` config test | Faster in isolation (`126.2ms` vs `249.8ms` p50), but cookie dependency waits for `cdp.connect`: `conc_auth_session` **`35.01s`** vs `conc_signin` **`32.89s`** med | **Measured; not adopted** | [020](experiments/020-concurrent-snapshot-restore-and-readiness.md) |
| **PR #26 (`cdp-relay.py` `TCP_NODELAY` + `allow_reuse_address`)** | Rebuilt guest (`managed-b`): **`35.29s → 36.40s` med (`+3.1%`, `1/5` wins)**; cold `103.12s → 104.14s` | **Closed (PR #26)** | [021](experiments/021-managed-guest-pr25-pr26-evaluation.md) |
| **PR #25 (`managed/init` `/dev/shm` + safe Chromium flags)** | Rebuilt guests: C (`/dev/shm`) `33.80s → 33.35s` med (`-1.3%`, `3/5` wins, `+6.00s` cold, `+2.31s` trace, no disk I/O drop); D (9 safe flags) `36.35s → 37.08s` med (`+2.0%`, `0/5` wins clean); 3 timer/lifecycle flags excluded on fidelity grounds | **Closed (PR #25)** | [021](experiments/021-managed-guest-pr25-pr26-evaluation.md) |

## Workload / Config Wins (Emilia)

| Opportunity | Measured Impact | Location |
|---|---|---|
| Raise `max_concurrent` from `3` → `8` (or machine-appropriate default) | Local warm `60.89s` → **`37.79s`** | Emilia `pinball/pinball.toml` |

## Investigated & Deferred (Dead Ends / Conditional Wins)

- **Shortening Emilia's 3000ms `chatPoller` delay in test mode:** Explicitly excluded. Never modify production application code to make tests pass or run faster; `chatPoller` delay is real shipped product behavior.
- **`cpus=1` on Emilia M4 (`E3`):** `+10.0%` slower at `w=8` (`37.85s` vs `34.40s` med), `+30.5s` cold (`137.30s` vs `106.78s`); even `cpus=1, w=10` (`36.09s`) lost to `cpus=2, w=8`. Keep `cpus=2`. See [018](experiments/018-matrix-b-through-h-comparison.md).
- **`global-lpt` / `proj-lpt` scheduling on `w=8` (`F v2`):** Split files fixed the monolith stall (`154s → 36.95s`), but `global-lpt` inflated `test.total` `+25.2s` (`+4.94s` wall vs `legacy` `32.01s`). Removed from production in PR #18 (preserved in Git history at `c052cea`); revisit only on `w>=16` hosts. See [013](experiments/013-critical-path-scheduling.md) and [018](experiments/018-matrix-b-through-h-comparison.md).
- **`cache.no-flush=on` on disposable leaf overlays (`E1`):** Deferred from PR #21 (zero net wall gain at `w=8`, avoids weakening guest flush durability semantics). See [011](experiments/011-qemu-hvf-guest-virtualization.md).
- **Prewarmed VM pool on 10-core M4:** Reached `0.0ms` median wait (`2.88s` for 24 restores), but hot on-demand `w=8` was faster (`2.34s`, `10.3 tests/s`, `3.55 GiB` vs `5.53 GiB` RSS). Revisit **only** on 32+ core hosts with spare RAM/CPU. See [003](experiments/003-prewarmed-vm-pool.md).
- **Guest RAM below `2048 MiB` for Emilia:** `1536 MiB` timed out (`1/12` in `462.8s`) under Chromium + Wrangler/workerd. See [004](experiments/004-guest-ram-and-concurrency.md).
- **QEMU `-nodefaults -no-user-config`:** Only shaved `1.0ms` (`84.0ms` → `83.0ms`). Not worth extra flag divergence.
- **Cross-device snapshot sharing:** Reverted for correctness (skipped mobile branch UI steps under mobile emulation).

## 100-Test ≤ 10s Feasibility Model

Calibrated against measured M4 runs (`runs/2026-12-29-macos-m4-24gb-emilia/feasibility_model.json`):

| Scenario (100 tests) | Hardware | Workers | Est. Wall | ≤ 10s? |
|---|---|---:|---:|---|
| Baseline (`w=3`) | Mac mini M4 (10c, 24 GiB) | 3 | 93.58s | no |
| **Batch 2 Actual (`w=8`)** | Mac mini M4 (10c, 24 GiB) | 8 | **38.50s** | no |
| + Batched checks (+ hypothetical 3s poll removed; non-goal, prod code stays untouched) | Mac mini M4 (10c, 24 GiB) | 8 | ~27.86s | no |
| + Lightest guest (no CDP thrash) | Mac mini M4 (10c, 24 GiB) | 8 | ~18.19s | no |
| Full stack optimized | Apple M4 Max (16c, 64 GiB) | 16 | ~10.29s | borderline |
| Full stack optimized | **Apple M4 Ultra (32c, 128 GiB)** | 32 | **~6.18s** | **YES** |
| Full stack optimized | **Linux KVM (64 vCPU, 256 GiB)** | 32–64 | **~4.52–6.71s** | **YES** |
| 4× shard (25 tests/node) | **4× Mac mini M4 (24 GiB)** | 32 | **~6.11s** | **YES** |
| 4× shard (25 tests/node) | **4× Linux KVM (32 vCPU)** | 100 | **~4.35s** | **YES** |
