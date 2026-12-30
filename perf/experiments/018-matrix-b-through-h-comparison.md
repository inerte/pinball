# Experiment 018: Matrices B–H Interleaved Comparison on Mac mini M4

- **Status:** Complete experimental record (consolidated selectively onto `main`; see **Consolidation Disposition** below — Matrix G is NOT the final integrated `main`)
- **Owner:** `@benchmark` (branch `perf/measurement`)
- **Workload:** Emilia `0fa43fad` (56 scenarios, 95 executions: 56 Desktop Chrome + 39 iPhone 15, 18 device-isolated snapshots, zero Emilia prod modifications)
- **Host:** Mac mini M4 (`Apple M4`, 10 cores: 4P+6E, 24 GiB RAM, macOS 27.2.1 `26B131`, APFS, QEMU `11.2.0` HVF `mmap-v2`)

## Summary Matrix (Interleaved Same-Window Comparisons Only)

Never compare raw wall times across different windows — same-commit `B` shifted from `40.65s` (pre-restart swap spike) → `38.02–38.17s` (38–48 GiB free disk, 5.1 GiB RSS) → **`33.67–33.90s`** (56–66 GiB free disk, 6.9 GiB RSS, 0 swap). Every verdict below compares candidate vs baseline **inside the same interleaved window (`n=5`, `w=8`)**:

| Matrix | Comparison (Same Window) | Baseline Med (s) | Candidate Med (s) | Δ Med | Key Component Effect (Cumulative / Med) | Verdict |
|---|---|---:|---:|---:|---|---|
| **A** | `cee027a` standalone (pre-restart) | — | 40.63 | — | `w=3` cold `113.80s`, `w=3` warm `64.06s`; `guest.ready_check` `0ms` | Baseline A ([report](../runs/2026-12-30-macos-m4-24gb-emilia-baseline-a/report.md)) |
| **B** | `6d89217` vs `A` (pre-restart*) | 38.16 | 40.65 | +2.49s* | Integrity checks `0ms` overhead; sequential `guest.ready_check` `+27.6s` cum (1 retry vs 27 in PR #12 Batch 1) | **Keep (Baseline B)** — correctness fixes ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-b/report.md)) |
| **C** | `B+C 98d5e81` vs `B` (`0` swap) | 38.02 | 38.87 | +0.85s (mean -0.83s) | `step.verify` **`-6.6%` cum (`-18.9%` med)**; `deduped` `0/1,971`; 0 flakes on 266 transitions | **Keep** — real `step.verify` win; 1.5–26× on HTTP/dup suites ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-c/report.md)) |
| **D1** | `B+D1 40db5dc` vs `B` (`0` swap) | 38.17 | 40.32 | +2.15s (mean -0.22s) | `wsReused=True` `96/96`; `browser.close` **`-57%` cum**; `cdp.connect` **`-12%` cum** | **Keep** — clean RTT reduction ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-d1/report.md)) |
| **E1** | `B+E1 4d86b96` vs `B` (`0` swap) | 33.90 | 33.86 | -0.04s (mean +0.08s) | `qemu.create_overlay` **`5.51→0.27ms` (20.4× med)**; cold `106.78s` | **Keep** — removes overlay forks & race ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-e1/report.md)) |
| **E3** | `cpus=1` vs `cpus=2` on `B+E1` (`0` swap) | **34.40** | 37.85 (`w=8`), 36.09 (`w=10`) | **+3.45s (+10.0%)** | Cold `+30.5s` (`137.30s` vs `106.78s`); loses every round | **Dead end — keep `cpus=2`** ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-e3/report.md)) |
| **F v1** | `329ec08` monolithic `schedule*.spec.ts` | 34.90 | 89s (`proj`), 154s (`glob`) | **+2.6–4.4× slower** | Caught Playwright monolith-file stall; stopped early | **Bug fixed in `69f6709`** (`#40`) |
| **F v2** | `03e23f1` split files (`legacy` / `proj-lpt` / `global-lpt`) | **32.01** (`legacy`) | 33.35 (`proj`), 36.95 (`glob`) | **+1.34s / +4.94s** | `global-lpt` halved workers (`16→8`) & balanced busy (`32.9–33.3s`), **but** raised `test.total` **`+25.2s` (+10.5%)** | **Keep `legacy` default**; LPT opt-in for `w>=16` ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-f-v2/report.md)) |
| **G** | **`B+C+D1+E1+H` (`b14cbcf`) vs `B`** (`0` swap) | 33.67 | **33.10** | **-0.57s (-1.7%, 4/5 rounds)** | Test med **`-11.1%`** (`2021→1797ms`), `step.verify` **`-19.8%` med**, `cdp.connect` **`-23.2%`**, `browser.close` **`-55.4%`**, `create_overlay` **`19.4×` med** | **Winner (Matrix G)** ([report](../runs/2026-12-30-macos-m4-24gb-emilia-matrix-g/report.md)) |
| **H** | `ed0c6ba` `--shard 1/2` + `2/2` smoke | — | 49/49 + 46/46 | — | 0 overlap, union `95/95` | **Verified** (Linux KVM pending CI) |

*\*Matrix B pre-restart quiet rounds r3–r5: A `38.16s` vs B `38.01s` med; r1–r2 had a `+1461 MiB` system swap spike.*

## Consolidation Disposition (`main` vs Experimental Matrix G)

> **Important:** **Matrix G (`b14cbcf`) was an experimental integration worktree**, NOT the final integrated `main` (it included deferred `cache.no-flush=on` and unmerged PR #20 concurrent assertions). The authoritative integrated `main` baseline is recorded separately in Experiment 019.

| Original PR / Item | Exact Ref | Disposition |
|---|---|---|
| **PR #23** (Correctness: cache integrity, seq `ready_path`, redaction) | `6d89217` → `0d2cbec` | **Landed on `main`** |
| **PR #21 E1** (`clonefile(2)`, overlay lock/pre-create, ephemeral save guard) | `4d86b96` / `8799288` | **Landed on `main`** (integrated with PR #23 sidecar + strict integrity) |
| **PR #21 `cache.no-flush=on`** | `4d86b96` | **Deferred** (zero net wall gain at `w=8`; avoids weakening flush durability semantics) |
| **PR #21 E2** (`runtime/managed/init` `/dev/shm` + Chromium flags) | `ffebffc` | **Deferred to Draft PR #25** (requires managed guest rebuild & measurement) |
| **PR #21 E3** (`cpus=1` vs `cpus=2`) | Matrix E3 | **Rejected** (`+10.0%` slower at `w=8`; keep `cpus=2`, docs retained) |
| **PR #24 D1** (CDP WS reuse, parallel emulation, leaf teardown) | `40db5dc` | **Landed on `main`** |
| **PR #24 D2** (`runtime/managed/cdp-relay.py` `TCP_NODELAY`) | `8899e3d` | **Deferred to Draft PR #26** (requires managed guest rebuild & measurement) |
| **PR #22** (Weighted sharding, `--shard-weights`, hardened Linux KVM bench workflow) | `ed0c6ba` / `0ed667a` | **Landed on `main`** (sharding correctness verified; distributed wall times are projections) |
| **PR #18** (Zero-padded spec filenames `case-00..55.spec.ts` + Exp 013–014 docs) | `c052cea` (full LPT) | **Simplified & landed on `main`** (LPT & duration history removed from prod, preserved in Git history at `c052cea` for `w>=16`) |
| **PR #20** (Concurrent wave-planned `verify()` assertions) | `98d5e81` / `ac9e9c7` | **Left open & unmerged** (dedicated follow-up to make concurrent assertions default language behavior) |

## Pending (Deferred Draft PRs / CI)

- **D2 (Draft PR #26, `8899e3d`):** `runtime/managed/cdp-relay.py` (`TCP_NODELAY` + `allow_reuse_address = True`) — requires managed guest rebuild (`root.qcow2`). Not runnable in `emilia-wt-perf` without `.local/isolated` build artifacts.
- **E2 (Draft PR #25, `ffebffc`):** `runtime/managed/init` (remove `--disable-dev-shm-usage` + background suppression flags) — requires managed guest rebuild (`initrd`). Same limitation.
- **Linux KVM (`gha-ubuntu-latest-kvm`):** `.github/workflows/linux-kvm-bench.yml` ready for manual `workflow_dispatch`.

## Key Lessons

1. **Interleaved A/B + host-state logging is non-negotiable.** A `~7s` swing occurred on the exact same commit (`B`: `40.65s → 33.67s`) purely from swap/page-cache/disk-headroom differences.
2. **Real hardware beats pure trace simulation.** `global-lpt` looked like a `-1.6s` to `-2.3s` win in simulation, yet cost **`+4.94s`** on real M4 hardware because launching the 8 heaviest tests simultaneously and interleaving both device snapshots inflated cumulative work by **`+25.2s`**.
3. **Biggest remaining levers (not yet applied):**
   - **Pinball / Emilia config:** `restore_path` (lightweight health endpoint instead of `GET /signin` SSR) removes **`~24–37s` cumulative** (`~3–5s` wall-equivalent at `avg_conc=7.4`) while preserving backend-down detection!
   - **Workload constraint (PR #15):** Emilia's `chatPoller.start(..., 3000)` (`~49s` cumulative, longest single test `~3s`) is real shipped production behavior and is **explicitly excluded** as an optimization target — never modify production code for tests.
   - **Note:** Never sum overlapping cumulative savings to claim a wall-clock total.
