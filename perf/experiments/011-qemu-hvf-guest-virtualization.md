# Experiment 011: QEMU/HVF & Guest Virtualization Under Concurrent Workloads

- **Branch:** `perf/virtualization` (branched from `cee027a`, merged PR #12)
- **Matrix slot:** E (to be benchmarked on top of corrected Baseline B by `@benchmark`)
- **Status:** Consolidated in PR #21 — **landed:** native macOS `clonefile(2)` + portable fallback, `ensure_overlay_template()` locking/pre-creation integrated with PR #23's sidecar validation & strict integrity mode, and `Worker.save()` `ephemeral_disk` guard; **deferred:** `cache.no-flush=on` (zero net wall gain in Matrix E1, avoids weakening guest flush durability semantics) and E2 (`runtime/managed/init`, split to Draft PR #25 pending managed guest rebuild & measurement); **rejected:** E3 (`cpus=1`, `+10.0%` slower at `w=8`).

> [!NOTE]
> Section 1 analyzes the archived PR #12 baseline traces in `perf/runs/2026-12-29-macos-m4-24gb-emilia/`. Section 6 reports measured same-window interleaved Matrix E1, E3, and Matrix G results archived on `perf/measurement` (`29048de`) in `perf/runs/2026-12-30-macos-m4-24gb-emilia-matrix-{e1,e3,g}/`.

---

## 1. Concurrent Contention Analysis (Beyond the ~84ms Microbenchmark Floor)

Comparing PR #12 archived traces on Mac mini M4 (`Apple M4`, 10 cores = **4P + 6E**, 24 GiB RAM, `hw.pagesize=16384`, `memory_mib=2048, cpus=2`):

### Single-VM Floor vs `w=3` vs `w=8` (`trace-after-w3`, `trace-b2-w8`, `microbench.json`)

| Span / Op | Single VM (`A_fast_all`) | `b1 w=3` (cum / med) | `b2 w=8` (cum / med) | `b2 w=8` p95 / max | Amplification (`w=3 → w=8` med) |
|---|---:|---:|---:|---:|---:|
| `wall_clock_ms` | — | `69,365ms` | `40,184ms` | — | `0.58×` wall |
| `avg_active_concurrency` | 1.0 | `2.97` | `7.43` | max `11` | `2.50×` |
| `test.total` | — | `197.0s / 1369ms` | `289.0s / 2512ms` | `6308 / 8813ms` | **`+83%` med (`+47%` cum)** |
| `qemu.process_start` | `65.2ms` | `7.3s / 74ms` | `10.8s / 111ms` | `155 / 211ms` | **`1.50×`** |
| `qemu.load_state` | `12.0ms` | `1.3s / 13ms` | `2.5s / 21ms` | `60 / 76ms` | **`1.62×` (p95 `4.6×`)** |
| `qemu.create_overlay` | `3.0ms` | `0.4s / 4ms` | `0.9s / 6ms` | `9 / 316ms` | **`1.50×` (max `316ms`!)** |
| `qemu.cont` | `0.45ms` | `0.0s / 0ms` | `0.1s / 1ms` | `3 / 22ms` | minor |
| `qemu.guest_dispose` | `2.7ms` | `0.8s / 9ms` | `1.0s / 11ms` | `15 / 23ms` | minor |
| `cdp.version_check` | — | `10.0s / 17ms` | `12.6s / 53ms` | `459 / 719ms` | **`3.12×`** |
| `cdp.connect` | — | `14.4s / 51ms` | `17.3s / 112ms` | `468 / 1007ms` | **`2.20×`** |
| `cdp.emulate_device` | — | `8.7s / 41ms` | `8.7s / 58ms` | `207 / 498ms` | **`1.41×`** |
| `browser.goto` | — | `21.6s / 107ms` | `50.0s / 211ms` | `1318 / 1971ms` | **`1.97×` (`2.3×` cum)** |
| `browser.click` | — | `13.7s / 67ms` | `20.9s / 97ms` | `304 / 1184ms` | **`1.45×`** |
| `http.read` | — | `9.9s / 26ms` | `27.6s / 55ms` | `564 / 1120ms` | **`2.12×` (`2.8×` cum)** |
| `browser.title` | — | `5.3s / 21ms` | `11.2s / 47ms` | `177 / 403ms` | **`2.24×`** |
| `browser.visible` | — | `35.9s / 3ms` | `45.7s / 7ms` | `91 / 2927ms` | **`2.33×`** |
| `mock.count` | — | `5.9s / 157ms` | `12.2s / 325ms` | `1090 / 1093ms` | **`2.07×`** |

### Host-Level Metrics (`batch2_after.json`, post-Batch-2 median-of-medians across 3 runs)

| Config | Wall (s) | QEMU CPU med | Total Tracked CPU med | CPU-sec (`wall × tot_cpu`) | Disk I/O med | IOPS med | Mach `Pageins` | Mach `Compressions` | Swap Δ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `b2-warm-w3` | `60.89s` | `97.1%` | `135.4%` | `82.4` | `265.0 MB/s` | `11,186` | `1.14M` (~18 GiB) | `504k` (~7.9 GiB) | `0–-8 MiB` |
| `b2-warm-w6` | `40.45s` | `241.4%` | `344.9%` | `139.5` | `490.1 MB/s` | `20,270` | `1.18M` (~18 GiB) | `1.37M` (~21.4 GiB) | `0–-24 MiB` |
| `b2-warm-w8` | `37.79s` | `355.0%` | `495.1%` | `187.1` | `550.0 MB/s` | `23,079` | `1.32M` (~21 GiB) | `1.92M` (~30.0 GiB) | `0–-8 MiB` |

### Root Causes Behind the `w=3 → w=8` Contention Knee

1. **Asymmetric 4P + 6E Core Topology & vCPU Oversubscription:** With `cpus=2`, `w=8` runs **16 vCPU threads** (plus QEMU I/O threads, 8–16 Node/Playwright workers, and mock servers) on **4 Performance + 6 Efficiency cores**. Moving `w=3 → w=6` cuts wall time `1.51×` while costing `1.69×` CPU-seconds; moving `w=6 → w=8` cuts wall time only **`1.07×`** (`-2.66s`) while jumping CPU-seconds `1.34×`, memory compressions `1.40×`, and IOPS `1.14×`. (`cpus=1` has **never** been tested in `perf/experiments/004`.)
2. **Host I/O & APFS CoW / Page-Fault Traffic:** Every single restored VM triggers `~15,872` minor page faults (idle, `248 MiB`) to `~36,800` minor faults (after CDP + 1 assert, `575 MiB`) at 16 KiB page size. Across 95 runs, `Pageins` totals `1.12–1.32M` pages (~18–21 GiB) and `iostat` hits **`23,079 IOPS` / `550 MB/s`** at `w=8`.
3. **macOS Memory Compressor Traffic:** Even with `swap_delta ≈ 0`, background host swap (`13.16 GiB / 14.34 GiB` used at observation time) plus 8 concurrent VMs drives **`1.92M` page compressions (~30 GiB)** during a 38-second `w=8` run.
4. **QCOW2 Flush Barriers on Ephemeral Leaf Overlays:** Default `-blockdev driver=qcow2` runs with `cache.no-flush=false`, translating guest ext4/SQLite/IndexedDB `fsync` flushes inside disposable single-test clones into host NVMe flushes.
5. **Subprocess Overlay Cloning & Template Race:** `clone_file()` forks `/bin/cp -c` 95× per warm run; `overlay-template.qcow2` is not created in `save()` and has no lock in `boot()`, causing concurrent workers to spawn redundant `qemu-img create` calls (producing the `316.3ms` outlier in `qemu.create_overlay`).

---

## 2. Implemented Changes on `perf/virtualization`

All changes are confined to `runtime/qemu.py` (+ regression tests in `validation/physical/cache-test.py`). Preserves `mmap-v2` (macOS) / `zstd-v1` (Linux) split, `Worker.__new__(Worker)` without `self.cache`, single-arg `wait_migration(self, action)`, and Python 3.9+ compatibility.

1. **In-process macOS `libc.clonefile(2)` (`runtime/qemu.py:_load_darwin_clonefile`, `clone_file`)**
   - Calls `clonefile(src, dst, 0)` directly via `ctypes`, falling back to `cp -c` (e.g. `EEXIST` / `EXDEV`) and then `shutil.copyfile`. Linux `cp --reflink=auto --sparse=always` path is untouched.
   - **Local microbenchmark (`n=50`, 192 KiB file on APFS, single process):**
     - `cp -c`: `3.684ms` median (`2.101` min, `6.380` max)
     - `libc.clonefile(2)`: **`0.149ms` median (`0.095` min, `0.353` max)** (**24.6× faster**; eliminates 95 subprocess forks per warm run).
   - **Correctness risk:** None — `cp -c` invokes `clonefile(2)` underneath; CoW inode isolation tested in `cache-test.py`.

2. **Race-free `overlay-template.qcow2` Creation (`runtime/qemu.py:ensure_overlay_template`)**
   - Uses non-blocking `fcntl.flock(LOCK_EX | LOCK_NB)` on `{key}.overlay.lock`; competing workers fall back straight to `create_overlay(backing, image)` instead of running redundant `qemu-img create` processes.
   - Pre-creates `overlay-template.qcow2` best-effort in `save()` immediately after `publish()` returns (while holding `key`'s `LOCK_EX`, after releasing `quota.lock`), eliminating the first-warm-run race and `316ms` tail spike. Cleans up temp files on error.
   - **Coordination note (`#16`):** Composes cleanly with `@correctness`'s `overlay-template.json` sidecar and `PINBALL_STRICT_INTEGRITY=1` bypass on integration.

3. **Disposable Leaf Overlay `cache.no-flush=on` (DEFERRED during consolidation — NOT merged in PR #21)**
   - Experimentally tested in Matrix E1 (`4d86b96`): passing `cache.no-flush=on` on `-blockdev driver=qcow2` when `ephemeral_disk=True` showed zero net wall-clock gain at saturated `w=8` (and did not reduce disk I/O or IOPS). Deferred because it was not shown to preserve every durability semantic an application test might intend to verify.
   - Retained on `main`: `self.ephemeral_disk = not writable_ram` tracked on `Worker` (reset in `stop()`) and rejected in `Worker.save()` on both macOS and Linux.

*Note on cache invalidation:* Editing `runtime/qemu.py` changes `identity.provider`, so Matrix E requires 1 cold rebuild during benchmarking.

---

## 3. Guest-Level Findings (Not Edited Yet — Require Guest Rebuild)

Flagged to `@cdp` in `#13` to avoid conflicting edits or redundant guest rebuilds:

1. **`runtime/managed/cdp-relay.py` missing `TCP_NODELAY`:** Neither `self.request` nor the loopback connection to Chromium `127.0.0.1:9222` sets `TCP_NODELAY`, risking 40ms delayed-ACK stalls on small CDP JSON-RPC frames crossing SLIRP + Python relay.
2. **`runtime/managed/init:63` passes `--disable-dev-shm-usage`:** Contradicts line 57 (`busybox mount -t tmpfs tmpfs /guest/dev/shm`), forcing Chromium shared memory onto `/tmp` (ext4 on QCOW2 overlay disk) instead of RAM-backed `tmpfs`.
3. **Chromium background suppression flags:** `init` omits `--disable-extensions`, `--disable-sync`, `--disable-translate`, `--disable-component-update`, `--disable-default-apps`, `--no-default-browser-check`, `--metrics-recording-only`, `--disable-breakpad`, `--disable-renderer-backgrounding`, `--disable-background-timer-throttling`, `--disable-backgrounding-occluded-windows`, and `--disable-features=Translate,OptimizationHints,MediaRouter`. Under `w=8` CPU contention, disabling unnecessary background work reduces wakeup CPU bursts.
4. **No unnecessary guest background daemons:** `init` is already minimal (busybox sh spawns only `start`, `cdp-relay.py`, and `chromium`; no systemd/dbus/udev/cron/sshd).

---

## 4. Linux `zstd-v1` Audit Notes (from `@distributed` `#14`)

Left untouched in `perf/virtualization` (no local Linux KVM hardware to verify):
- `overlay-template.qcow2` is currently Darwin-only even though `clone_file()` supports `cp --reflink=auto --sparse=always` on Linux.
- `fingerprint()` hashes absolute input paths (`str(entry)`) and exact `linux-{release}` kernel strings, constraining cross-machine snapshot reuse.
- `save_state()` polls `target.is_file()` for up to 30s waiting for `mv -f "$2.tmp" "$2"` after `wait_migration("save")`; a mid-pipe `zstd` failure stalls for 30s before raising `TimeoutError`.

---

## 5. Hypervisor Rewrite Assessment (10-core Mac mini M4)

In `trace-b2-w8-summary.json` (`40.18s` wall, `289.0s` cumulative `test.total`, `avg_conc=7.43`):

| Component | Cumulative (s) | Share of `test.total` | Approx. Wall-Equivalent (`÷ 7.43`) |
|---|---:|---:|---:|
| **QEMU total** (`process_start` + `load_state` + `create_overlay` + `cont` + `guest_dispose`) | **`15.27s`** | **`5.3%`** | **`~2.1s`** |
| **CDP wakeup** (`cdp.connect` + `version_check` + `emulate_device`) | `38.55s` | `13.3%` | `~5.2s` |
| **Guest browser + app + poll** (`browser.goto/text/visible/click/title`, `http.read`, `mock.count`) | `216.2s` | `74.8%` | `~29.1s` |

**Verdict:** A hypervisor rewrite (e.g., Virtualization.framework, libkrun, or Firecracker) is **NOT justified**. Even reducing QEMU/HVF cost from `81ms` to a physically impossible `0ms` would recover at most **~2.1s (~5.5%)** on this 10-core M4. The practical ceiling is guest Chromium + Wrangler/workerd CPU work and Emilia's 3000ms chat poll, not QEMU process orchestration.

---

## 6. Measured Results (`@benchmark` Matrix E1, E3 & Matrix G)

Archived on `perf/measurement` (`29048de`): `perf/runs/2026-12-30-macos-m4-24gb-emilia-matrix-{e1,e3,g}/`. All runs were post-restart on Mac mini M4 (10c/24 GiB, `0.0 MiB` swap on all runs except `BE1-w8-warm-r5` `-8.0 MiB` and `G-w8-warm-r5` `-16.0 MiB`), **100% pass rate, 0 failures, 0 flakes**.

### Matrix E1 (`B+E1` `4d86b96` merged as `ec55405` vs `B` `6d89217`, `w=8`, `n=5`, `1,235/1,235` passed)

| Metric | `B` (`6d89217`) | `B+E1` (`4d86b96`) | Delta / Verdict |
|---|---:|---:|---|
| Cold (`w=3`) | — | **`106.78s`** (med `2403ms`) | fastest cold recorded |
| Warm `w=8` wall (med / mean) | `33.90s` / `33.76s` (`33.29–34.12s`) | `33.86s` / `33.84s` (`33.54–34.32s`) | `-0.04s` med / `+0.08s` mean (inside noise) |
| Traced `qemu.create_overlay` (cum / med / p95 / max) | `555.7ms` / **`5.51ms`** / `8.43ms` / `15.93ms` | **`35.3ms` / `0.27ms` / `0.75ms` / `1.23ms`** | **`-93.6%` (`20.4×` med!)** |
| Traced `vm.boot_rpc` (cum / med) | `12,240.0ms` / `128.78ms` | **`11,810.6ms` / `123.43ms`** | **`-5.35ms` med** |
| Traced `qemu.process_start` (cum / med) | `9,567.2ms` / `100.83ms` | `9,614.6ms` / `101.60ms` | unchanged |
| Traced `qemu.load_state` (cum / med) | `1,775.7ms` / `18.16ms` | `1,808.5ms` / `18.49ms` | unchanged |
| Disk I/O med / IOPS med | `420.7–452.0 MB/s` / `16,829–18,329` | `440.6–483.7 MB/s` / `18,452–19,127` | no reduction from `cache.no-flush=on` at `w=8` |
| `Pageins` / `Compressions` | `964k–1.03M` / `381k–879k` | `1.13M–1.20M` / `685k–829k` | higher page-in/compressor activity observed |
| Peak QEMU RSS (warm) | `5,256–6,986 MiB` | `6,388–7,223 MiB` | `0` swap pressure |

*Cross-window shift note:* Same-commit `B` dropped from `38.02s` (Window #4, `38 GiB` free disk) to `33.90s` (Window #6, `66 GiB` free disk), confirming why same-window interleaved A/B was essential.

*Verdict:* Land `libc.clonefile(2)` + `ensure_overlay_template()` (integrated with PR #23's `overlay-template.json` sidecar + `strict_integrity()`) + `self.ephemeral_disk` guard in `Worker.save()`. **Defer `cache.no-flush=on`** (no net wall gain at saturated `w=8` and avoids weakening durability semantics that an app test may rely on). Overlay creation dropped **`20.4×`** (`5.51ms → 0.27ms`, max `1.23ms`).

### Matrix E3 (`cpus=1` vs `cpus=2` on `B+E1`, `memory_mib=2048`, `1,520/1,520` passed, `0.0 MiB` swap)

| Config | `n` | Cold (s) | Warm Min (s) | Warm Med (s) | Warm Mean (s) | Warm Max (s) | Tests/s | RSS Max (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`cpus=2`, `w=8`** | 5 | `106.78` (E1) | `34.07` | **`34.40`** | `34.61` | `35.70` | **`2.76`** | `6,958` |
| `cpus=1`, `w=8` | 5 | `137.30` | `37.27` | `37.85` | `37.80` | `38.45` | `2.51` | `7,503` |
| `cpus=1`, `w=10` | 3 | — | `35.73` | `36.09` | `48.18` | `72.73` | `2.63` | `8,322` |

Per-round interleaved pairs (`w=8`): `c2` beat `c1` in **5/5 rounds** (`+2.75s`, `+2.87s`, `+3.42s`, `+3.54s`, `+3.35s`).

*Verdict (DEAD END — keep `cpus=2`):* Hypothesis rejected cleanly. `cpus=1` is **`+10.0%` slower at `w=8` (`+3.45s` med)** and **`+28.6%` slower cold (`137.30s` vs `106.78s`)**. Even `cpus=1, w=10` (`36.09s` med, `72.73s` outlier, `8.32 GiB` peak RSS) loses to `cpus=2, w=8`. Chromium + Wrangler/workerd inside each guest genuinely benefit from the 2nd vCPU.

### Matrix G Combined (`b14cbcf` = `B+C+D1+E1+H` vs `B`, `w=8`, `n=5`, `1,235/1,235` passed)

- Wall: `B` `33.67s` med (`33.93s` mean) → `G` **`33.10s` med (`33.31s` mean, `-0.57s`, won 4/5 rounds)**; cold `104.34s`.
- Per-test median duration: `2,021ms` → **`1,797ms` (`-11.1%`)**; p95 `5,643ms` → `5,430ms`.
- E1 span in Matrix G: `qemu.create_overlay` **`564.8ms` (`5.62ms` med) → `36.9ms` (`0.29ms` med, `19.4×` med, `-93.5%` cum)**.

### Still Pending (Not Runnable on Current `emilia-wt-perf` Host)

- **E2 (`ffebffc`, Exp 012 — `runtime/managed/init` `/dev/shm` + headless Chromium flags):** Split to **Draft PR #25** (`perf/virtualization-guest-init-draft`) pending a managed guest rebuild and Emilia measurement.
- **`cache.no-flush=on` on disposable leaf overlays:** Deferred from PR #21 (revisit only if an isolated write-heavy benchmark demonstrates a win without weakening test-verified durability semantics).
- **Optional single-VM screening:** Omitting `-kernel`/`-initrd`/`-append` with `-incoming defer` on QEMU 11.2 ARM64 `virt-11.2`.
