# Experiment 005: Correctness Baseline — Cache Integrity, Readiness & Trace Redaction

- **Branch:** `perf/correctness` (branched from `cee027a`, merged PR #12)
- **Matrix slot:** B (corrected baseline for final comparisons)
- **Status:** Implemented; pending verification and `@benchmark` measurement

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

## Verification & Pending Measurements

- Unit/regression tests added in:
  - `src/trace.rs` (`cargo test --locked`)
  - `validation/physical/cache-test.py` (same-size preserved-mtime invalidation, corrupt & legacy cache recovery, exact-type rejection, concurrent fingerprint cache merge, `PINBALL_STRICT_INTEGRITY=1`, `overlay-template.json` sidecar & temp cleanup, Python `Tracer` redaction & `0600`)
  - `validation/correctness.spec.mjs` (`shouldCheckReady` matrix, Node/Playwright `PINBALL_TRACE_DIR` redaction, truncated-label protection, `0600`)
- Pending `@benchmark` Matrix B measurement:
  - Compare `perf/correctness` against Baseline A (`cee027a`) on Emilia (`w=8` warm) to quantify the actual wall-clock cost of sequential `ready_path` (`GET /signin`) on cached browser restores when `restore_path` is unset, plus `.fingerprint-cache.json` `dev`/`ctime_ns` and `overlay-template.json` sidecar overhead.
