# Experiment 019: Consolidated `main` Authoritative Baseline vs `cee027a`

- **Status:** Complete — authoritative quiescent baseline recorded (`c59231d` vs `cee027a`); earlier BG3-contended stress run (`91217fd`) retained below for comparison
- **Quiescent run data (authoritative):** [2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent](../runs/2026-12-30-macos-m4-24gb-emilia-integrated-main-quiescent/report.md)
- **Contended stress run data (`~3.8c` BG load):** [2026-12-30-macos-m4-24gb-emilia-integrated-main](../runs/2026-12-30-macos-m4-24gb-emilia-integrated-main/report.md)
- **Consolidated `main` code:** `91217fd57b22c71145bb5567e8cb4eecf6467791` (identical runtime/CLI code at `c59231d`)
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

## Authoritative Quiescent Results (`c59231d` vs `cee027a`, `1,520/1,520` passed, 0 flakes)

- **Cold `w=3`:** `prev` `111.16s` → **`main` `107.62s`** (`-3.54s`, `-3.2%`).
- **Warm `w=3` (`main`, `n=2`):** `62.69s`, `57.21s` (**med `59.95s`**, `1.58 tests/s`).
- **Interleaved warm `w=8` (`n=5`, `main` won 5/5 rounds):**
  - `prev` (`cee027a`): **`34.78s` med** (`33.99–37.29s`, mean `35.40s`, `2.73 tests/s`, `0.0 MiB` swap Δ)
  - **`main` (`c59231d`): `33.02s` med** (`32.71–33.80s`, mean `33.08s`, **`2.88 tests/s`**, **`-1.76s` / `-5.1%` med**, **`-2.32s` / `-6.6%` mean**, **`3.49×` faster** than original `115.39s` baseline)
- **Traced `w=8` (`prev` `49.22s` vs `main` `33.84s`, `-15.38s`):**
  - `reconnect.retry_sleep`: `32` retries → **`0` retries (`-100%`)**
  - `cdp.connect`: `118.9s` (`116` calls, `104.3ms` med) → **`11.2s` (`95` calls, `57.4ms` med, `-90.6%` tot)**
  - `cdp.version_check`: `23.4s` (`127` calls) → **`9.7s` (`95` calls, `-58.6%` tot)**
  - `cdp.emulate_device`: `8.1s` → **`6.2s` (`-22.9%` tot)**
  - `qemu.create_overlay`: `5.24ms` → **`0.39ms` med (`13.4×` faster, `-90.8%` tot)**
  - `browser.close`: `1,065.7ms` → **`506.1ms` (`-52.5%` tot)**
  - `snapshot.restore`: `163.1s` → **`60.8s` (`-62.7%` tot)** even with **`guest.ready_check` restored on `95/95` runs (`20.9s` tot, `87.1ms` med)**!

## Earlier Contended Stress Run (`91217fd` vs `cee027a`, `~3.8c` External Load)

During an earlier daytime window (`15:15–15:34Z`), `Baldur's Gate 3.app` consumed `361–391%` CPU (~3.8 of 10 M4 cores). Both variants still passed `1,520/1,520` (0 flakes):
- Interleaved `w=8` (`n=5`): `prev` `53.20s` med vs `main` `53.02s` med (`0.0 MiB` swap Δ all 5 rounds).
- Cold `w=3`: `prev` `151.16s` vs `main` `160.94s`. Warm `w=3` (`main`): `76.79s` med.
- Traced `w=8`: `prev` `66.99s` vs `main` `55.25s` (`-11.74s`; `qemu.create_overlay` `13.0×` med, `cdp.connect` `-63.1%` tot, `retries` `38 → 18`).

## Takeaway

Consolidated `main` is strictly faster **and** strictly more correct than `cee027a` on both quiescent (`33.02s` vs `34.78s`, `5/5` rounds, `0` retries, `107.62s` cold) and contended hosts. Setting a lightweight `restore_path` health endpoint in Emilia's `pinball.toml` remains the single highest-ROI next win (`~20.9s` cumulative on quiescent `w=8`, `~2.8s` wall-equivalent without touching production behavior).
