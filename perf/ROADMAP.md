# Pinball Performance Roadmap

Living prioritized list of optimizations anchored to measured data in [runs/](runs/) and [experiments/](experiments/).

## Completed & Measured (`perf/investigation`)

| Optimization | Measured Impact (Emilia 95 runs, Mac mini M4) | Details |
|---|---|---|
| `mock_server.py` `poll_interval=0.005` | `worker.dispose`: `49.9s` → `1.1s` (**45× faster**) | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Persistent locked `.verified/{key}.json` (incl. `disk.qcow2`) | `digest_ram` + `digest_disk`: `33.2s` → **`0ms` warm** | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Skip `ready_path` SSR on cached browser restores | `guest.ready_check`: `67.2s` (27 retries) → **`0ms` (0 retries)**; warm `w=8`: `44.07s` → **`37.79s`** | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Raise `max_concurrent` CLI cap (`5 → 32`) | Optimal on M4 24 GiB is `w=8` (`0` swap, `5.28 GiB` peak RSS) | [004](experiments/004-guest-ram-and-concurrency.md) |
| Persistent Python worker + QMP `MIGRATION` events + APFS `overlay-template.qcow2` + `SIGKILL` leaf disposal | `A_current` `174.2ms` → `A_fast_all` **`84.0ms`** (`load_state` `45.5ms` → `12.0ms`, `overlay` `12.2ms` → `3.0ms`) | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |
| Cached `fingerprint()` file digests | CLI fingerprint: `951ms` → **`125–236ms`** warm | [002](experiments/002-pipeline-overhead-batch1-batch2.md) |

## Next High-ROI Pinball Wins

| Priority | Opportunity | Est. Impact | Complexity | Confidence |
|---:|---|---|---|---|
| 1 | **Validate Batch 2 on Linux KVM CI** (`gha-ubuntu-latest-kvm`) and compare against `macos-m4-24gb` | Confirm Linux gains + update [machines/gha-ubuntu-latest-kvm.md](machines/gha-ubuntu-latest-kvm.md) | Low | High |
| 2 | **Batch independent read-only checks inside `verify()`** (`Promise.all`) | `-5%` (`navigation`) to `-23%` (`chat-seeded`) scenario body | Low | Medium-High |
| 3 | **Reduce `cdp.emulate_device` / `cdp.connect` contention** (e.g., Chromium mobile flags or lighter wakeup) | `-10–20s` cumulative at `w=8` | Medium | Medium |
| 4 | **Static graph-weighted `--shard INDEX/TOTAL`** in `src/main.rs` | Better balance across CI shards as branch trees grow | Low | Medium |
| 5 | **Benchmark on high-core hosts** (M5 Max 128 GiB, AWS KVM c7i/c8i) to validate scaling past `w=8` | Real data points for the ≤10s model | Low | High |

## Workload / Config Wins (Emilia)

| Opportunity | Measured Impact | Location |
|---|---|---|
| Raise `max_concurrent` from `3` → `8` (or machine-appropriate default) | Local warm `60.89s` → **`37.79s`** | Emilia `pinball/pinball.toml` |

## Investigated & Deferred (Dead Ends / Conditional Wins)

- **Shortening Emilia's 3000ms `chatPoller` delay in test mode:** Explicitly excluded. Never modify production application code to make tests pass or run faster; `chatPoller` delay is real shipped product behavior.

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
