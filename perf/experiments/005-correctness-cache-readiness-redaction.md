# Experiment 005: Correctness Baseline — Cache Integrity, Readiness & Trace Redaction

- **Branch:** `perf/correctness` (branched from `cee027a`, merged PR #12)
- **Matrix slot:** B (corrected baseline for final comparisons)
- **Status:** Implemented, verified (`@verifier` `#52`), and measured (Matrix B, `perf/measurement` `29048de`)

## Hypothesis & Motivation

PR #12 delivered ~3× faster warm runs, but introduced or exposed three correctness/privacy risks that must be fixed before establishing the final baseline (Matrix B):

1. **Cache & snapshot integrity (`runtime/qemu.py`)**
   - `.fingerprint-cache.json` and `.verified/{key}.json` keyed only on `(ino, mtime_ns, size)`. A same-size edit with preserved `mtime_ns` (`os.utime()` / `cp -p` / `touch -t`) or cross-device inode reuse (`st_dev`) silently bypassed invalidation.
   - `.fingerprint-cache.json` lived in `Path(cache_dir).parent` (shared across project namespaces), had no schema version, and saved without a file lock (concurrent CLI runs could clobber each other's newly hashed entries) or `fsync`/cleanup.
   - `overlay-template.qcow2` (macOS APFS) lacked a backing/template metadata check and leaked `.tmp` files if `qemu-img create` failed mid-way.
   - No opt-in mode existed to bypass cached digests and verification markers for zero-trust verification.
2. **Post-restore application readiness (`runtime/index.ts`)**
   - PR #12 Batch 2 skipped `ready_path` on all cached browser restores (`key !== null && useBrowser`). Because QEMU `slirp` (`hostfwd`) accepts host-side TCP handshakes even when nothing listens on `app_port` inside the guest, a restored Chromium page showing stale rendered DOM could falsely pass while the backend process was dead whenever `restore_path` was unset.
   - `fetch()` response bodies in `checkReady()`, `checkAdapter()`, and browserless `restore_check` were not cancelled on completion/error.
3. **Trace redaction (`src/trace.rs`, `src/main.rs`, `src/environment.rs`, `runtime/index.ts`, `runtime/qemu.py`)**
   - `PINBALL_TRACE_DIR` JSONL writers emitted raw `args` across Rust, TypeScript, and Python without applying `--redact-file` / `PINBALL_REDACT_FILE`, stripping URL credentials/queries/fragments, stripping control chars, or enforcing `0600` file permissions.
   - `src/main.rs` read `--redact-file` only to validate UTF-8 and did not pass it to `src/trace.rs` or to `qemu.py` subprocesses spawned via `src/environment.rs`.
   - `verify()` and `sequence()` in `runtime/index.ts` truncated `label.slice(0, 80)` *before* redaction, allowing a partial secret prefix to leak across index 80.

## Changes Implemented

- **`runtime/qemu.py`**
  - Added `file_fingerprint()` (`dev`, `ino`, `mtime_ns`, `ctime_ns`, `size`) with exact `type(v) is int` validation and 64-hex SHA-256 validation; used in both `cached_digest()` and `vmstate_fingerprint()`.
  - Moved `.fingerprint-cache.json` into the owner-only (`0700`) per-project `cache_dir` with `version: 1`, `0600` atomic writes (`fsync` + temp cleanup), and locked merge-on-save (`dirty_map`) under `.fingerprint-cache.lock`.
  - Added `PINBALL_STRICT_INTEGRITY=1` (`strict_integrity()`) to bypass `.fingerprint-cache.json`, `.verified/{key}.json`, and `overlay-template.qcow2` and recompute full SHA-256 digests on every invocation (zero overhead when unset).
  - Hardened macOS `overlay-template.qcow2` with `overlay-template.json` sidecar (`backing` path + `backing_fp` + `template_fp`), `fsync`, and `.tmp` cleanup on failure.
  - Updated `Tracer` to load `PINBALL_REDACT_FILE` (or `PINBALL_RUN_OPTIONS.redactFile`), recursively redact keys/strings (longest-first), strip URL userinfo/query/fragment (`?`/`#` on `path`/`url` keys), strip control chars, and write `0600` JSONL inside `0700` trace dirs.
- **`runtime/index.ts`**
  - Added `shouldCheckReady(key, useBrowser, restorePath)` returning `key === null || !useBrowser || !restorePath`, so cached browser restores without `restore_path` verify `ready_path` **sequentially** after `connectBrowser()` (avoiding Batch 1's parallel 2-vCPU thrashing regression). When `restore_path` is set, it replaces `ready_path` on cached browser restores.
  - Cancelled `fetch()` response bodies cleanly in `finally` blocks.
  - Added `sanitizeUrl`, `sanitizeTraceString`, `sanitizeTraceValue`, `PINBALL_REDACT_FILE` fallback, `0600` trace files, and pre-truncation redaction of `label` in `verify()` / `sequence()`.
  - Redacted `entries[index].name` / `branches[i].name` in `test.step(...)` labels.
- **`src/trace.rs`, `src/main.rs`, `src/environment.rs`**
  - Added `trace::configure_redactions()`, recursive `redact_value()` / `redact_str()` (longest-first secret replacement, control-char removal, URL userinfo/query/fragment stripping, `?`/`#` stripping on `path`/`url` keys), and `0600`/`0700` permissions on Unix.
  - Wired `--redact-file` contents into `trace::configure_redactions()`, passed `PINBALL_REDACT_FILE` to Playwright, and forwarded `redact_file` via `qemu_config()` to `run_qemu_command()` (stripped before exporting `PINBALL_QEMU_CONFIG`).
- **`docs/branches.md`**
  - Documented post-restore readiness guarantees (`ready_path` vs `restore_path`), `PINBALL_TRACE_DIR` redaction, and `PINBALL_STRICT_INTEGRITY=1`.

## Invariants Preserved

- No behavioral assertion weakening, no Emilia production changes, no device matrix changes.
- `mmap-v2` (macOS APFS HVF) and `zstd-v1` (Linux KVM) remain separate; device-isolated snapshots preserved.
- `validation/physical/cache-test.py` test doubles preserved (`Worker.__new__(Worker)` without `self.cache`; single-arg `wait_migration(self, action)`).
- Python 3.9+ compatibility maintained.
- `runtime/index.js` rebuilt locally and left unstaged.
- Note: `runtime/qemu.py` (`provider`) and `runtime/index.js` (`runtime`) fingerprint hashes change once on upgrade, triggering one cold cache rebuild.

## Verification & Measured Matrix B Results

- Unit/regression tests (all passing on `6d89217`):
  - `cargo fmt --check`, `cargo test --locked` (22/22 incl. 2 new `trace::tests`), `cargo build --release --locked`
  - `python3 validation/verify.py`, `python3 validation/physical/guest-adapter-test.py`, `python3 -m py_compile`
  - `python3 validation/physical/cache-test.py` (same-size preserved-`mtime_ns` invalidation, corrupt & legacy cache recovery, bool-as-int rejection, concurrent merge-on-save, `PINBALL_STRICT_INTEGRITY=1`, `overlay-template.json` sidecar & temp cleanup, Python `Tracer` redaction & `0600`)
  - `pnpm exec playwright test validation/flush.spec.mjs validation/http.spec.mjs validation/remember.spec.mjs validation/correctness.spec.mjs` (11/11), `node --test validation/devices.test.mjs` (2/2), `leaderboard.py --check`
  - Live CLI trace smoke test: `PINBALL_TRACE_DIR` + `PINBALL_REDACT_FILE` produced `cli-*.jsonl` mode `0600` with `cli.[REDACTED]` (2 spans)
- **Measured Matrix B vs A interleaved (`w=8`, `n=5`, Emilia `0fa43fad` 56/95, Mac mini M4 10c/24 GiB, `1,235/1,235` passed, 0 failures, 0 flakes; archived on `perf/measurement` in `perf/runs/2026-12-30-macos-m4-24gb-emilia-matrix-b/`):**
  - *Host noise caveat:* rounds 1–2 occurred during a pre-restart swap spike (`A-w8-warm-r1` `swap_delta=+1461.4 MiB`, `mem_free_min=30%`); rounds 3–5 and both traced runs settled near zero swap (`-40.1` to `0.0 MiB`).
  - **All 5 rounds (`n=5`):** A (`cee027a`) med `38.16s` (mean `40.87s`, min `37.28s`, max `51.66s`) vs B (`6d89217`) med `40.65s` (mean `44.37s`, min `37.88s`, max `55.28s`, cold `w=3` `151.78s`).
  - **Quiet rounds r3–r5 (`n=3`):** A `39.20, 38.03, 38.16s` (**med `38.16s`**) vs B `37.88, 40.65, 38.01s` (**med `38.01s`**).
  - **Traced `w=8` spans** (A `40.90s` wall vs B `39.17s` wall; cumulative across 95 restores — not additive to wall):

| Span | A (`cee027a`) | B (`6d89217`) | Notes |
|---|---:|---:|---|
| `snapshot.restore` | 55,217.7 ms (388.6 med) | 76,556.2 ms (510.3 med) | +21.3s cum from sequential `ready_check` |
| `guest.ready_check` | 0.0 ms (0 calls) | **27,561.8 ms (167.2 med, p95 735.8, 96 calls)** | Sequential `GET /signin` SSR (`restore_path` unset); 1 retry vs 27 in PR #12 Batch 1 |
| `cdp.connect` | 16,687.2 ms (101.7 med) | 16,051.0 ms (88.0 med) | — |
| `cdp.version_check` | 15,983.0 ms (67.9 med) | 11,664.1 ms (44.5 med) | — |
| `cdp.emulate_device` | 8,917.2 ms (43.7 med) | 8,135.6 ms (45.5 med) | — |
| `reconnect.retry_sleep` | 11.0 ms (1 call) | 11.3 ms (1 call) | No Batch 1 vCPU-thrashing retries |
| `qemu.integrity_check` | 32.5 ms (0.19 med) | 28.1 ms (0.20 med) | Zero overhead from `st_dev`+`st_ctime_ns` |
| `qemu.verified_check` | 23.9 ms (0.12 med) | 21.3 ms (0.13 med) | Zero overhead |
| `qemu.create_overlay` | 514.9 ms (5.41 med) | 526.8 ms (5.37 med) | Zero overhead from `overlay-template.json` |
| `cli.qemu_tool_fingerprint` | 173.3 ms | 170.6 ms | Zero overhead |

  - **Verdict:** All three correctness/privacy fixes ship with zero measurable cache/integrity/fingerprint overhead (`0.20ms` med `integrity_check`, `5.37ms` med `create_overlay`, `170.6ms` `fingerprint`), while restoring sequential `ready_path` eliminates stale-DOM false positives against dead backends with only 1 reconnect retry (vs 27 in PR #12 Batch 1's parallel SSR). Projects with expensive SSR `ready_path` can configure a lightweight non-SSR `restore_path` to avoid the `27.6s` cumulative SSR cost on cached browser restores.
  - *(Note: Subsequent post-restart zero-swap interleaved windows on `perf/measurement` re-measured B fresh alongside C/D1/E1/G; after pruning/disk headroom, B ran `33.67–38.17s` med across those windows.)*
