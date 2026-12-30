# AGENTS.md

Guide for AI agents and contributors working in `inerte/pinball`.

## Repository Map

- `src/` — Rust CLI, parser, semantic checker, compiler, and Playwright TypeScript codegen (`main.rs`, `language.rs`, `semantics.rs`, `environment.rs`, `backend.rs`, `devices.rs`, `diagnostic.rs`, `trace.rs`).
- `runtime/` — Packaged `pinball-runtime` npm package:
  - `index.ts` → compiled to gitignored `index.js` via `node runtime/scripts/build.mjs` (runs on `prepack`).
  - `qemu.py` — QEMU/HVF/KVM snapshot worker and cache manager.
  - `mock_server.py` — Local HTTP mock/cassette server bridged into guest VMs.
  - `guest-adapter.py`, `managed_guest.py`, `managed/` — Guest image builder and init/CDP relay.
- `examples/` — Runnable example projects (`banking`, `branching`, `tasks`).
- `validation/` — Compiler, runtime, and physical VM test suites (`verify.py`, `*.spec.mjs`, `physical/`).
- `docs/` — Architecture, branching, guide, mocks, and compiler micro-benchmark docs.
- `perf/` — Cross-machine performance archive, machine profiles, experiments (including dead ends), portable benchmark harness, and auto-generated leaderboard.
- `skills/pinball/SKILL.md` — Skill installed in *host* application repositories.

## Local Build & Validation

```sh
cargo fmt --check
cargo test --locked
cargo build --release --locked
node runtime/scripts/build.mjs
pnpm install --frozen-lockfile

# Fast checks
python3 validation/verify.py
pnpm exec playwright test validation/flush.spec.mjs validation/http.spec.mjs validation/remember.spec.mjs
python3 validation/physical/cache-test.py

# Physical VM suites (macOS ARM64 HVF or Linux x86_64 KVM)
python3 validation/physical/managed.py
python3 validation/physical/framework.py --quick
```

If `perf/` is present, also verify the leaderboard after changing `perf/runs/*/summary.json`:

```sh
python3 perf/scripts/leaderboard.py --check
```

## Critical Invariants & Gotchas

- **Never modify production application code to make tests pass or run faster (PR #15).** Do not add test-only modes, environment flags, shortened delays/timers (e.g., Emilia's 3000ms `chatPoller` interval), or special-case bypasses to a host/benchmark application. Isolate external dependencies only at the network boundary via `[mocks.services.*]` and optimize via Pinball itself, branch snapshots, and concurrency.
- **Rebuild `runtime/index.js` after editing `runtime/index.ts`.** `runtime/index.js` is gitignored and generated via `node runtime/scripts/build.mjs` (`stripTypeScriptTypes`). Never stage `runtime/index.js`.
- **Rebuild the Rust CLI after editing `runtime/qemu.py` when testing `pinball cache`.** `src/environment.rs:manage_cache` embeds `runtime/qemu.py` at compile time with `include_str!("../runtime/qemu.py")`.
- **`runtime/qemu.py:fingerprint()` hashes `index.js` (`runtime`) and `qemu.py` (`provider`).** Changing either invalidates every cached snapshot key and triggers a cold rebuild. Check `df -h` and clear stale snapshot caches when iterating locally.
- **Keep macOS and Linux snapshot formats separate:**
  - macOS APFS HVF uses `mmap-v2` (`memory-backend-file` + `x-ignore-shared`, native `libc.clonefile(2)` with `cp -c` CoW fallback).
  - Linux KVM uses `zstd-v1` (`zstd -1 -T1`, anonymous guest RAM) because `share=on` on ext4 stalls boot ~6× and GitHub Actions `/dev/shm` is only ~3.9 GiB.
- **Device-isolated snapshots are intentional.** CDP device emulation overrides (`viewport`, `userAgent`, `hasTouch`, `isMobile`) do not persist across snapshot save/restore once CDP detaches, so never share snapshots across device projects.
- **Preserve test doubles in `validation/physical/cache-test.py`.**
  - Tests instantiate `Worker.__new__(Worker)` without `self.cache`; keep `getattr(self, "cache", None)` fallbacks.
  - Tests monkeypatch `machine.wait_migration = lambda action: ...`; keep `wait_migration(self, action)` single-arg.
- **`mock_server.py` `serve_forever()` must pass a short `poll_interval`.** Python's default `0.5s` blocks `server.shutdown()` for ~500ms per test.
- **`ready_path` vs `restore_path`:** `ready_path` validates cold boots, browserless restores, and runs sequentially after `connectBrowser()` on cached browser restores when `restore_path` is unset; `restore_path` replaces it as an explicit lightweight post-restore check. `PINBALL_STRICT_INTEGRITY=1` bypasses persistent `.fingerprint-cache.json`, `.verified/{key}.json`, and `overlay-template.qcow2`.
- **Compiler strictness:** Unused/unreachable operations, unused parameters, duplicate implementations, and redundant wrappers are rejected at compile time (`src/semantics.rs`).
- **Python compatibility:** Keep scripts compatible with Python 3.9+ (avoid backslashes inside f-string expressions and bare `X | Y` type syntax without `from __future__ import annotations`), since macOS ships Python 3.9 in `/usr/bin/python3`.

## Performance Workflow (`perf/`)

- Tracing is opt-in and zero-overhead when unset: pass `PINBALL_TRACE_DIR=/tmp/pb-trace`.
- Benchmark scripts in `perf/scripts/` must stay portable — never commit hardcoded user paths; accept `--project` or `PINBALL_BENCH_PROJECT`.
- Store compact metrics (`summary.json` schema v1, `report.md`, small JSONs) in `perf/runs/YYYY-MM-DD-<machine-id>-<workload>/`.
- Keep multi-MB raw traces and SVG timelines in gitignored `perf/artifacts/`.
- Use controlled same-window interleaved comparisons (`n >= 5` warm runs in an exclusive host window with CPU, memory, swap, and disk pressure tracking; cold runs separated from warm stats) before drawing wall-clock conclusions, and clearly distinguish measured results from projections.
- Record both wins and dead ends in `perf/experiments/NNN-<slug>.md`, update `perf/machines/<machine-id>.md`, and refresh `perf/README.md` with `python3 perf/scripts/leaderboard.py --update`.

## CI & Releases

- `.github/workflows/ci.yml` runs two jobs: `validation` (fmt, cargo tests, build, `verify.py`, Playwright specs, `cache-test.py`, `guest-adapter-test.py`, `devices.test.mjs`) and `managed-guest-kvm` (real Linux KVM `managed.py`).
- `.github/workflows/release.yml` uses regular SemVer (`v0.1.0`, `v0.1.1`, ...), runs automatically after `Pinball CI` succeeds on `main` (and supports manual `workflow_dispatch`), and publishes `linux-x64`, `linux-arm64`, and `darwin-arm64` CLI archives plus `pinball-runtime-<version>.tgz` and `SHA256SUMS`.
- Keep `pinball version` / `--version` / `-V` working with `PINBALL_VERSION` fallback to `CARGO_PKG_VERSION`.
