# Experiment 015: Linux KVM Path & Distributed/Sharded Execution

- **Status:** Implemented minimal sharding improvement + CI-compatible Linux KVM benchmark workflow on `perf/distributed` (verified by `@verifier` `#52`; Matrix H 2-shard smoke check passed `49/49` + `46/46` = `95/95` disjoint `#51`)
- **Base commit:** `cee027aa78fd93c5bd7f28ccd2027298679226d1` (PR #12 merged on `main`)
- **Hardware constraint:** No local Linux KVM host is available on this Mac mini M4 (`Darwin 27.2.0 arm64`). All Linux KVM numbers below are either previously recorded in PR #12 (`perf/experiments/001`, `perf/machines/gha-ubuntu-latest-kvm.md`) or clearly marked **projections**. All sharding tables are **offline simulations** on Emilia's real compiled IR (`0fa43fad`: 56 scenarios, 95 device executions, 9 logical branches, 18 device-isolated snapshots) using measured durations from `perf/runs/2026-12-29-macos-m4-24gb-emilia/`.

---

## 1. Summary of Findings

1. **Two structural gaps in existing `select_shard` (`src/main.rs`):**
   - **Scenario count instead of execution count:** Emilia has 17 Desktop-Chrome-only scenarios (1 execution each) and 39 dual-device scenarios (2 executions each) = 56 scenarios / 95 executions. Counting `1` per scenario produced `execs=[22, 18, 27, 28]` (`max_cum=87.5s`, `1.30×` imbalance) at `total=4` when evaluated out-of-sample on `batch2_after.json` `w=8` mean durations.
   - **Source-order chunking of oversized branches:** `"Signed in with onboarding skipped"` has 25 direct tests (105.0s cumulative, ranging 0.5s–11.5s). Slicing it in arbitrary source order into chunks of `cap = ceil(N / total)` clusters slow tests together (e.g., at `total=8`, `current` gave `max_cum=50.4s`, `1.50×` imbalance).
   - **Why naive static op-counting fails:** Weighting by `environments.len() * operation_count` made imbalance *worse* (`1.26×` vs `1.18×` at `total=4`, `1.52×` vs `1.50×` at `total=8`) because wall time is dominated by waits like Emilia's 3000ms chat polling delay rather than AST operation count.
2. **Historical durations are highly predictive across Pinball versions (out-of-sample):**
   - Pearson correlation between `baseline.json` `warm-1` (`w=3`, pre-PR #12) and `batch2_after.json` `w=8` mean: **`r = 0.921` (`n=56`)**.
   - Pearson correlation between `batch2_after.json` `w=3` and `batch2_after.json` `w=8` mean: **`r = 0.965` (`n=56`)**.
3. **Minimal sharding improvement implemented in `src/main.rs` (zero control plane):**
   - **Default (no `--shard-weights`):** Weight scenarios by `environments.len().max(1)` (actual execution count), keep subtrees ≤ `w_cap` intact, chunk oversized branches up to `w_cap`, and break shard ties by `(current_load, new_ancestors_count, current_branch_count, shard_index)` (true snapshot-locality affinity). Beats or ties `current` across every `total = 2..8`.
   - **Optional `--shard-weights PATH`:** Accepts a flat JSON object `{"<scenario name>": <positive_ms>}`, splits oversized branches into individual tests for LPT packing while preserving small-subtree cohesion, uses median per-environment fallback for unseen scenarios, and hashes the weights file into `run_cache_key()`.
   - Helper script: [perf/scripts/shard_weights.py](../scripts/shard_weights.py) (`extract` from report JSON or `PINBALL_TRACE_DIR`; `analyze` via `pinball explain --shard`).
4. **Device-scoped sharding cuts redundant cold snapshot builds sharply:**
   - Because snapshots are device-isolated, splitting `total=4` as **2 Desktop Chrome + 2 iPhone 15** (via `--device`) builds **`20–21`** `(branch, device)` snapshots across shards vs **`28–30`** for whole-suite sharding (ideal = 18) and **`55`** for naive round-robin.
   - At `total=8` (4+4 per device): **`27–30`** snapshots vs **`46–59`** whole-suite and **`82`** naive round-robin.
5. **Linux KVM `zstd-v1` audit notes (no unverified `runtime/qemu.py` edits):**
   - Keep `mmap-v2` (macOS APFS) and `zstd-v1` (Linux ext4 KVM) strictly separate.
   - Added manual `workflow_dispatch` CI workflow [.github/workflows/linux-kvm-bench.yml](../../.github/workflows/linux-kvm-bench.yml) to measure `validation/physical/managed.py` on `gha-ubuntu-latest-kvm` with `PINBALL_TRACE_DIR`.

---

## 2. Out-of-Sample Sharding Simulation (Emilia IR, 56 scenarios / 95 execs)

> **Data provenance:** Simulations only — NOT physical multi-machine runs. Train weights: `baseline.json` `warm-1` (`w=3`, pre-PR #12). Evaluation target: mean per-execution durations across `batch2_after.json` `w=8` runs (cumulative `268.9s` across 95 executions).

### Imbalance (`max_shard_cum_s / mean_shard_cum_s`) and Sum of Unique Branches (`b`, ideal = 9)

| `total` | Naive RR | Current (`count+chunk`) | `env-chunk` (new default) | `env-split` (rejected) | `--shard-weights` (`dur-split`, OOS `bl w=3`) |
|---:|---:|---:|---:|---:|---:|
| 2 | — | `1.04× (b=10)` | **`1.04× (b=10)`** | `1.13× (b=11)` | **`1.01× (b=10)`** |
| 3 | — | `1.12× (b=13)` | **`1.10× (b=12)`** | `1.22× (b=13)` | **`1.10× (b=13)`** |
| 4 | `1.14× (b=28)` | `1.30× (b=14)` | **`1.13× (b=14)`** | `1.16× (b=15)` | **`1.15× (b=15)`** |
| 5 | — | `1.18× (b=16)` | **`1.18× (b=16)`** | `1.25× (b=16)` | **`1.07× (b=23)`** |
| 6 | — | `1.41× (b=16)` | **`1.38× (b=18)`** | `1.14× (b=24)` | **`1.11× (b=24)`** |
| 8 | `1.52× (b=42)` | `1.50× (b=23)` | **`1.43× (b=21)`** | `1.29× (b=28)` | **`1.13× (b=30)`** |

**Why `env-split` was rejected as default:** Splitting oversized branches without duration weights regressed `total=2` (`1.04× → 1.13×`), `total=3` (`1.12× → 1.22×`), and `total=5` (`1.18× → 1.25×`). Chunking by execution count (`env-chunk`) strictly improves or ties `current` across all `total = 2..8`. Individual splitting is enabled **only** when measured `--shard-weights` are supplied.

### Real CLI Verification (`target/debug/pinball explain --shard I/N`, verified disjoint `n=95`)

Evaluated out-of-sample on mean per-execution durations across `batch2_after.json` `w=8` runs (cumulative `268.9s` across 95 executions). Weights extracted via `perf/scripts/shard_weights.py extract` from `baseline.json` (4-run median including `cold-1`).

| Config | Strategy | Executions / Shard | Unique Branches (`b`, ideal=9) | Unique `(branch, device)` (`bd`, ideal=18) | Max Cum (s) | Imbal | Max Wall @ w=4 (s) |
|---|---|---|---:|---:|---:|---:|---:|
| `total=4` | Naive round-robin (sim) | `[24, 24, 25, 22]` | 28 | 55 | 76.3 | `1.14×` | 21.5 |
| `total=4` | Prior `select_shard` (sim) | `[22, 18, 27, 28]` | 14 | 28 | 87.5 | `1.30×` | 23.4 |
| `total=4` | **`env-chunk` (CLI)** | `[24, 18, 26, 27]` | **14** | **28** | **75.6** | **`1.13×`** | **19.1** |
| `total=4` | **`--shard-weights` (CLI, `bl` med, train `1.007×`)** | `[21, 27, 24, 23]` | 15 | 29 | **75.1** | **`1.12×`** | 19.4 |
| `total=4` | Per-device `2 DC + 2 iPhone` `env-chunk` (CLI) | `[30, 26, 19, 20]` | — | **20** | 76.1 | `1.13×` | 20.8 |
| `total=4` | Per-device `2 DC + 2 iPhone` `--shard-weights` (CLI)* | `[34, 22, 21, 18]` | — | **20** | 81.0 | `1.21×` | 20.8 |
| `total=8` | Naive round-robin (sim) | `[11, 12, 13, 12, 13, 12, 12, 10]` | 42 | 82 | 51.2 | `1.52×` | 14.8 |
| `total=8` | Prior `select_shard` (sim) | `[13, 8, 14, 13, 11, 13, 13, 10]` | 23 | 46 | 50.4 | `1.50×` | 14.0 |
| `total=8` | **`env-chunk` (CLI)** | `[12, 12, 12, 11, 11, 13, 13, 11]` | **21** | **42** | **48.0** | **`1.43×`** | **12.9** |
| `total=8` | **`--shard-weights` (CLI, `bl` med, train `1.013×`)** | `[11, 15, 12, 14, 9, 11, 12, 11]` | 29 | 58 | **41.2** | **`1.23×`** | **10.5** |

*\*When combining `--device` with `--shard-weights`, pass device-filtered weights (`shard_weights.py extract --device "Desktop Chrome"`): using unfiltered dual-device totals weights dual-device Desktop scenarios ~2× heavier than single-device ones, causing `[34, 22]` on DC (`81.0s`).*

*(Note on weight source: extracting from `baseline.json`'s single `warm-1` run instead of the 4-run median including `cold-1` gave `1.13×` / `10.1s` at `total=8` in the offline simulation above. In-sample `trace-warm.json` durations reached `1.00–1.01×` across `total=2, 4, 8`.)*

---

## 3. Multi-Machine Execution, Snapshot Locality & Aggregation

No distributed control plane or cloud service is needed. Pinball shards are fully independent CLI invocations:

```sh
# Optional: pre-extract device-filtered historical durations from a prior CI run
python3 perf/scripts/shard_weights.py extract prior-report.json --device "Desktop Chrome" --out weights-dc.json
python3 perf/scripts/shard_weights.py extract prior-report.json --device "iPhone 15" --out weights-ip.json

# Run device-scoped shards across independent CI runners (avoids cross-device snapshot duplication)
pinball run --root app/pinball --device "Desktop Chrome" --shard 1/2 --shard-weights weights-dc.json --json > shard-dc-1.ndjson
pinball run --root app/pinball --device "Desktop Chrome" --shard 2/2 --shard-weights weights-dc.json --json > shard-dc-2.ndjson
pinball run --root app/pinball --device "iPhone 15"      --shard 1/2 --shard-weights weights-ip.json --json > shard-ip-1.ndjson
pinball run --root app/pinball --device "iPhone 15"      --shard 2/2 --shard-weights weights-ip.json --json > shard-ip-2.ndjson
```

### Avoiding Duplicate Branch Construction
1. **Per-device sharding (`--device X --shard I/N`)**: Reduces `(branch, device)` snapshot builds from `28–29 → 20` (`total=4`) vs whole-suite sharding while keeping warm wall time close (`20.8s` vs `19.1–19.4s`).
2. **Pre-warmed shared snapshot cache (CI/dedicated runners)**: Run a single prepare job (`pinball branch build "<leaf-branch>"`) before fanning out shards, and restore the cache at the **exact same filesystem path** (see Section 4 below).
3. **High-shard cold trade-off**: Notice `--shard-weights` (`dur-split`) trades branch locality (`b=23..30` vs `16..23`) for runtime balance (`1.07–1.13×` vs `1.18–1.50×`) when `total >= 5`. On **warm** caches, runtime balance wins unambiguously; on **cold** ephemeral runners without a prepare job, `env-chunk` (or per-device sharding) minimizes duplicate snapshot builds.

### Result Aggregation
- Pinball emits structured NDJSON events when `--json` is passed (`type: "test"` per execution). Concatenating per-shard `.ndjson` outputs yields a complete suite record without any coordinator server.
- For Playwright HTML/trace merges on opt-in `--unsafe-artifacts` runs, pass Playwright's `--reporter=blob` after `--` and run `npx playwright merge-reports`.

---

## 4. Linux KVM (`zstd-v1`) Audit & High-Core Scaling

### Code Audit (`runtime/qemu.py`, `gha-ubuntu-latest-kvm.md`, Exp 001)
No unmeasured edits were made to `runtime/qemu.py`. Key findings flagged for `@virtualization` and future Linux KVM validation:

1. **Snapshot format separation preserved:** `USE_MMAP_RAM = (platform.system() == "Darwin")` keeps `mmap-v2` on macOS APFS and `zstd-v1` (`zstd -1 -T1`) on Linux ext4 KVM. Pre-PR-#12 `ubuntu-latest` measurements (`perf/machines/gha-ubuntu-latest-kvm.md`): `~42s` warm prepare, `1m03s–2m18s` per shard (4 shards/device), `~4m00s` total warm CI.
2. **Absolute paths in `fingerprint()` and QCOW2 backing chains:** `runtime/qemu.py:fingerprint()` keys inputs by `str(entry)` (absolute path), and `create_overlay()` writes absolute backing-file paths. Cross-machine snapshot cache sharing therefore requires **identical checkout/cache paths** on builder and consumer runners (or `qemu-img rebase -u` + relative-path fingerprinting, which is a separate correctness/design change).
3. **Exact kernel release in `identity["host"]`:** `f"linux-{platform.release()}"` invalidates cached snapshots whenever a CI runner upgrades its patch kernel version. Keeping this is conservative for KVM live-migration state compatibility; do not drop it without cross-kernel migration testing.
4. **No `overlay-template.qcow2` on Linux:** Line 900 gates `overlay-template.qcow2` to `Darwin`, though `clone_file()` already implements `cp --reflink=auto --sparse=always` on Linux. Benchmark on Linux KVM before enabling.
5. **Single-threaded `zstd -1 -T1`:** Correct on 4-vCPU `gha-ubuntu-latest-kvm` (avoids oversubscription during concurrent builds). On 32–64 vCPU Linux servers, frame-parallel compression (`-T2`/`-T4`) is worth benchmarking once hardware is available.
6. **`save_state()` async rename wait:** After `wait_migration("save")` finishes, `runtime/qemu.py:424-430` polls `target.is_file()` for up to 30s waiting on `mv -f "$2.tmp" "$2"`. If `zstd` exits non-zero after QEMU closes the pipe, this surfaces as a 30s `TimeoutError` rather than an immediate error.
7. **Linux KVM `tmpfs` note:** On dedicated Linux servers with ≥64 GiB RAM (unlike 4-vCPU GHA runners with `/dev/shm = 3.9 GiB`), `mmap-v2` on `tmpfs` or NVMe XFS/Btrfs reflink is worth re-evaluating experimentally — NOT enabled blindly.

### High-Core Linux Server & Cluster Scaling (**Projections** from `feasibility_model.json`)
> **Explicitly flagged as mathematical projections** calibrated to measured Mac mini M4 runs — NOT measured on Linux KVM or multi-node hardware.

| Target (100 tests, full stack optimized) | Hardware | Total Workers | Projected Wall (s) |
|---|---|---:|---:|
| Single-node M4 baseline (PR #12 `w=8`, measured 95 runs) | Mac mini M4 (10c, 24 GiB) | 8 | **37.79s** (measured) |
| Single-node Linux KVM | 64 vCPU, 256 GiB | 32–64 | ~4.52–6.71s (projected) |
| 4-node cluster (`25 tests/node`) | 4× Mac mini M4 (24 GiB) | 32 | ~6.11s (projected) |
| 4-node cluster (`25 tests/node`) | 4× Linux KVM (32 vCPU) | 100 | ~4.35s (projected) |

---

## 5. Reproducible CI Benchmark Workflow

Because no local Linux KVM host is available, [.github/workflows/linux-kvm-bench.yml](../../.github/workflows/linux-kvm-bench.yml) provides a manual `workflow_dispatch` job (zero cost on push/PR) that:
1. Enables `/dev/kvm` and installs `qemu-system-x86`, `qemu-utils`, `cpio`, `libarchive-tools`, `zstd`.
2. Records `uname -a`, `nproc`, `/proc/meminfo`, `df -h / /dev/shm`, `qemu-system-x86_64 --version`, `zstd --version`, and `pinball doctor` (verified live: `pinball doctor` emits JSON directly without requiring `--json`).
3. Runs `PINBALL_TRACE_DIR=/tmp/pb-trace-kvm python3 validation/physical/managed.py` and summarizes it via `perf/scripts/analyze_trace.py`.
4. Uploads the compact summary artifact (`host.txt`, `doctor.json`, `managed.log`, `trace-managed-summary.json`).

## 6. Validation

- Rust unit tests added in `src/main.rs` (`shard_weights_parsing_and_weighted_distribution`):
  - JSON validation (rejects array, zero, negative, string, bool; rounds floats ≥ 1)
  - Execution-count weighting balances dual-device vs single-device scenarios
  - `--shard-weights` splits oversized branches evenly with median per-env fallback for unseen tests
  - New-ancestor affinity tie-break preserves snapshot locality
  - `run_cache_key()` changes when `--shard-weights` bytes change
- Existing unit tests (`shard_parsing_and_branch_aware_distribution`) remain untouched and passing via backwards-compatible `select_shard` wrapper.
- Integration verification run after `@benchmark` Window #1 ended:
  - `cargo fmt --check`: pass
  - `cargo test --locked`: **21/21 passed** (`0.01s`)
  - `cargo build --locked`: pass
  - `python3 validation/verify.py`: pass
  - `target/debug/pinball explain --shard I/N` via `perf/scripts/shard_weights.py analyze` on Emilia IR (`0fa43fad`, read-only): verified disjoint across `total=4` (`n=95`), `total=8` (`n=95`), `total=2` Desktop Chrome (`n=56`), and `total=2` iPhone 15 (`n=39`).
- Matrix H end-to-end 2-shard smoke check (`@benchmark` `#51`, run on Matrix G warm cache, Emilia `0fa43fad`):
  - `--shard 1/2`: **`49/49` passed**
  - `--shard 2/2`: **`46/46` passed**
  - Overlap: **`0`**; union: **`95/95` passed** (`0` flakes)
- `pinball doctor` verified live to emit JSON directly without `--json` (matching `.github/workflows/linux-kvm-bench.yml`).
- Note: `runtime/qemu.py` and `runtime/index.ts` were NOT modified, so snapshot fingerprints (`provider`, `runtime`) are unchanged and no cold rebuild is triggered.
