# Experiment 019: Consolidated `main` (`91217fd`) Authoritative Baseline vs `cee027a`

- **Status:** Measured & archived (re-run on a quiescent host when convenient to update absolute overnight wall times)
- **Run data:** [2026-12-30-macos-m4-24gb-emilia-integrated-main](../runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md)
- **Consolidated `main`:** `91217fd57b22c71145bb5567e8cb4eecf6467791`
- **Previous baseline:** `cee027aa78fd93c5bd7f28ccd2027298679226d1` (PR #12)

## Scope of Consolidated `main`

- **Landed:**
  - PR #23 (`0d2cbec`) — cache integrity (`st_dev`+`st_ctime_ns`, locked `.fingerprint-cache.json`, `.verified/{key}.json`, `overlay-template.json` sidecar, `PINBALL_STRICT_INTEGRITY=1`), sequential `ready_path` when `restore_path` is unset, cross-stack `PINBALL_TRACE_DIR` redaction.
  - PR #21 (`9fcc4e7`) — native macOS `libc.clonefile(2)` + fallback, `{key}.overlay.lock` + `save()` pre-creation integrated with PR #23 sidecar/strict checks, `Worker.save()` `ephemeral_disk` guard. (`cache.no-flush=on` deferred; E2 split to Draft PR #25; E3 `cpus=1` rejected.)
  - PR #24 (`b611ddd`) — CDP `webSocketDebuggerUrl` reuse, parallel `emulateMedia` + `Emulation.*`, leaf-teardown detach skip. (D2 split to Draft PR #26.)
  - PR #22 (`203fabf`) — execution-weighted + `--shard-weights` sharding, `perf/scripts/shard_weights.py`, hardened `.github/workflows/linux-kvm-bench.yml` (`bash` + `set -euo pipefail`, `PINBALL_BIN`).
  - PR #18 (`0bff8dd`, merged with `--merge` preserving `c052cea`) — deterministic zero-padded spec filenames (`case-00..55.spec.ts`), `simulate_scheduler.py`, Exp 013–014 docs. (LPT & duration history removed from prod.)
  - PR #19 (`91217fd`) — benchmark archive (Matrices A–H), methodology (`017`–`018`), portable `run_interleaved.py`.
- **Left open:** PR #20 (concurrent assertions — planned as default language behavior in a dedicated follow-up), Draft PR #25 (E2 guest init), Draft PR #26 (D2 `cdp-relay.py`).

## Results Summary (`1,520/1,520` passed, 0 failures, 0 retries, 0 flakes)

Under ~3.8 cores of external daytime host load (`Baldur's Gate 3.app`, `361–391%` CPU):
- **Interleaved `w=8` (`n=5`):** `prev` (`cee027a`) **`53.20s` med** (`51.06–67.25s`, mean `55.72s`) vs consolidated **`main` (`91217fd`) `53.02s` med** (`50.71–67.20s`, mean `55.98s`, **`0.0 MiB` swap Δ on all 5 rounds**).
- **Cold `w=3`:** `prev` `151.16s` vs `main` `160.94s` (`+9.8s`, coinciding with `+1,026 MiB` vs `+735 MiB` swap growth and sequential `ready_path` checks on 18 branch builds + 95 leaves).
- **Warm `w=3` (`main`, `n=2`):** `78.77s`, `74.81s` (**med `76.79s`**).
- **Key traced `w=8` improvements (`main` `55.25s` vs `prev` `66.99s`):**
  - `qemu.create_overlay`: `10.03ms → 0.77ms` med (**`13.0×` faster**, `-90.6%` cum)
  - `cdp.connect`: `147.1s → 54.3s` cum (`-63.1%`, `-29.5%` med, `121 → 102` calls)
  - `reconnect.retry_sleep`: `38 → 18` retries (`-52.6%`)
  - `browser.close`: `2,125.8ms → 929.6ms` cum (**`-56.3%`**, `-57.2%` med)
  - `snapshot.restore`: `199.4s → 139.0s` cum (**`-30.3%`**) even with **`guest.ready_check` restored on `95/95` runs (`29.3s` cum, `185.1ms` med)**!

## Takeaway

Consolidated `main` delivers **stronger correctness guarantees** (cache integrity, sequential backend readiness, full trace redaction) at **parity or slightly faster wall-clock latency** than `cee027a` under identical host conditions — absorbing `29.3s` cumulative `guest.ready_check` cost via PR #21's overlay cloning and PR #24's CDP optimizations. Setting a lightweight `restore_path` health endpoint in Emilia's `pinball.toml` remains the single highest-ROI next win (`~24–37s` cumulative savings without touching production behavior).
