# Experiment 012: Guest Chromium `/dev/shm` & Background-Suppression Flags

- **Branch:** `perf/virtualization` (separate commit on top of `4d86b96` / Experiment 011 so E1 and E2 can be attributed independently)
- **Matrix slot:** E2 (**requires managed guest image rebuild**)
- **Status:** **Closed without merging (Draft PR #25 evaluated against rebuilt managed guest images in [Experiment 021](021-managed-guest-pr25-pr26-evaluation.md)).** `/dev/shm` alone (Variant C) showed mixed results (`-1.3%` med / `3/5` wins, but `+6.00s` cold, `+2.31s` trace, and no disk I/O drop); safe background-service suppression flags alone (Variant D) lost `0/5` paired rounds in the clean re-run (`+2.0%` med). The 3 timer-throttling/renderer-backgrounding/occlusion flags were excluded on behavioral fidelity grounds.

## Hypothesis

In `runtime/managed/init`:
1. Line 57 mounts `tmpfs` at `/guest/dev/shm`, which Linux defaults to 50% of guest RAM (1 GiB on a 2048 MiB guest, mode `1777`). Yet line 63 passes `--disable-dev-shm-usage`, forcing Chromium renderer/browser IPC shared memory segments onto `/tmp` (ext4 backed by the QCOW2 overlay disk) instead of RAM-backed `tmpfs`.
2. Chromium is launched without standard headless automation flags suppressing background services/timers (`--disable-extensions`, `--disable-sync`, `--disable-translate`, `--disable-component-update`, `--disable-breakpad`, `--metrics-recording-only`, `--disable-default-apps`, `--no-default-browser-check`, `--disable-renderer-backgrounding`, `--disable-background-timer-throttling`, `--disable-backgrounding-occluded-windows`, `--disable-features=Translate,OptimizationHints,MediaRouter`).

Under `w=8` concurrency on a 10-core M4 (`23,079 IOPS`, `550 MB/s` disk I/O in `batch2_after.json`), keeping Chromium SHM on `tmpfs` and disabling background services/throttling should reduce guest disk writes and restore-time CPU bursts with zero app/behavioral changes.

## Change

- File: `runtime/managed/init` (only Chromium launch flags; preserves `tmpfs /guest/dev/shm`, `--headless`, `--no-sandbox`, `--disable-gpu`, `--disable-background-networking`, `--host-resolver-rules`, `--no-first-run`, `--user-data-dir`, `--remote-debugging-port=9222`).
- **Did NOT add `--disable-ipc-flooding-protection`** (could mask runaway IPC storms).
- **Did NOT alter `runtime/managed/cdp-relay.py`** (owned by `@cdp` per `#18`).

## Correctness Risks & Verification Plan

- **SHM sizing risk:** Low on `memory_mib=2048` (`tmpfs` limit is 1 GiB and consumes RAM lazily only for written pages). Monitor `ram.bin`/snapshot size, guest stability, and `dmesg` / OOM behavior during Matrix E2 guest rebuild & full Emilia suite (including photo upload / vision tests), since SHM now sits in RAM instead of `disk.qcow2`.
- **Timer throttling note:** `--disable-background-timer-throttling` improves fidelity/responsiveness when Chromium is unthrottled, so monitor CPU usage in case background timers fire more aggressively under `w=8`.
- **Behavioral risk:** None expected — all added flags are standard Playwright/headless automation flags that do not alter DOM/CSS/JS/storage/network/device emulation semantics. Full Emilia 95/95 pass rate + `managed.py` physical validation required before adoption.
- **Cost:** Editing `runtime/managed/init` changes `managed_guest.py` input hash, requiring one managed guest rebuild (`pinball guest build`).
