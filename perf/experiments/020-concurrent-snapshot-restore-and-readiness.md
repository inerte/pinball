# Experiment 020: Concurrent Snapshot Restoration DAG & Emilia Readiness Endpoint Audit

- **Date:** 2026-12-30
- **Machine:** `macos-m4-24gb` (Mac mini M4, 10c 4P+6E, 24 GiB unified RAM, APFS, macOS 27.2.1, QEMU 11.2.0 HVF)
- **Base commit:** `main` `8d72efd` (`8d72efdf5f6aea12eecc2272aa478f980eb307ab`)
- **Branch:** `perf/concurrent-restore`
- **Workload:** Emilia (`2082afa4822b31f5412d5e90aca24fee090f6899`, **zero production code edits**), 56 scenarios, 95 executions (56 Desktop Chrome + 39 iPhone 15), `cpus = 2`, `memory_mib = 2048`, `w = 8`, `n = 5` interleaved warm rounds + 4 traced runs.
- **Run data:** [2026-12-30-macos-m4-24gb-emilia-concurrent-restore](../runs/2026-12-30-macos-m4-24gb-emilia-concurrent-restore/report.md)

## Hypothesis

On `main` (`8d72efd`), `reconnect()` executed every post-boot readiness and CDP step sequentially inside a single retry loop:

```text
vm.boot_rpc -> cdp.version_check -> cdp.connect -> cdp.emulate_device -> guest.ready_check/restore_check -> guest.adapter_check
```

Two structural inefficiencies inflated both median latency and tail retries:

1. **Unnecessary serialization.** Once `vm.boot_rpc` returns the guest endpoints, `guest.ready_check`, `guest.adapter_check`, and the browser chain (`cdp.version_check -> cdp.connect -> cdp.emulate_device`) are completely independent. Authenticated `guest.restore_check` (`page.request.get`) depends only on `cdp.connect` (for restored browser cookies), not on `cdp.emulate_device`.
2. **Whole-loop teardown on transient failure.** If any single component returned a transient `503` or hit a 1s per-request timeout after another component had already succeeded, the loop closed the browser socket and restarted the entire sequence from scratch, cascading into repeated `cdp.connect` 5s timeouts.

## Design & Correctness Guarantees (`runtime/index.ts`)

### Restoration Dependency Graph

```text
vm.boot_rpc
  ├── [useBrowser] cdp.version_check (2s cached / 1s cold)
  │     └── cdp.connect (assigns hostBrowser immediately; verifies 1 context, 1 page)
  │           ├── cdp.emulate_device (emulateMedia + parallel CDP overrides)
  │           └── [key && restore_path] guest.restore_check (page.request.get, sends browser cookies)
  ├── [shouldCheckReady && ready_path] guest.ready_check (5s cached / 1s cold)
  ├── [endpoint.adapter] guest.adapter_check (5s cached / 1s cold)
  └── [!useBrowser && key && restore_path] guest.restore_check (fetch)
```

`mock.scope` intentionally remains **after** snapshot restoration completes so mock scope state is bound only to a verified, active guest environment.

### Failure Handling & Cleanup

- **Independent per-component polling (`pollComponent`):** Each component retries only itself on transient errors with an abortable `10ms` backoff against the shared attempt `deadline`, never tearing down already-ready siblings.
- **Recovered error clearing:** Whenever a component succeeds (including after `cdp.connect` / `cdp.emulate_device` recover from a transient failure), its prior error is deleted from `stageErrors` and the stage is marked completed so recovered retries never mask a real failure in another component.
- **Independently enforced shared deadline & bounded teardown:** An independent `deadlineTimer` aborts `attemptAbort` at `deadline`, and in-flight Playwright/CDP calls (`connectOverCDP`, `emulateMedia`, `newCDPSession`, `session.send(...)`, and `p.request.get`) are raced against the abort signal (`raceAbort`) with late-resolution cleanup and rejection handlers. Error-path `closeBrowser` bounds `browser.close()` with a 2s timeout so stalled sockets cannot hang teardown. (Happy-path execution is unchanged, so the interleaved Emilia measurements below remain valid.)
- **Non-retryable fast-fail (`FatalStartupError`):** Browser version mismatch, invalid `webSocketDebuggerUrl`, or `contexts.length !== 1 || pages.length !== 1` immediately aborts sibling requests via `attemptAbort`.
- **Serialized teardown (`closeBrowser`):** Concurrent abort handlers share a single `closingBrowser` promise so socket closure always finishes before returning or retrying.
- **Stage-priority diagnostics:** On failure, errors are selected deterministically from uncompleted stages (`fatalFailure` -> `Chromium/CDP unavailable` -> `Guest application readiness failed` -> `Guest adapter readiness failed` -> `Guest restore validation failed`), and `restoreBranch()` attaches sanitized `{ error }` JSON (`restore failure`) when invalidating a cached branch.
- **No stale-DOM false positives (PR #23 preserved):** Tests never start until every required component succeeds.

## Emilia Readiness Endpoint Audit (Zero Production Edits)

Inspected Emilia `2082afa4` routes for a lightweight equivalent to the default `ready_path = "/signin"`:

| Endpoint | Mechanism | Equivalent? | Verdict |
|---|---|---|---|
| `/signin` (default `ready_path`) | Full Svelte 5 SSR + `auth()` + KV `getFeatureFlags` | Yes (baseline) | **Keep as default.** Fully hidden behind concurrent CDP discovery + connect + emulation. |
| `/robots.txt` | Served by Wrangler static `ASSETS` router before `worker.js` | **No** | **Rejected.** Does not prove Worker isolate liveness. |
| `/auth/session` | `@auth/sveltekit` route inside live Worker isolate (`loggingHandle -> authenticationHandle -> SvelteKitAuth + DB + AUTH_SECRET`), returns `200 OK` JSON on both signed-out (`null`) and signed-in (`{ user }`) states | Yes | **Measured; not adopted.** Faster in isolation (`126.2ms` vs `249.8ms` p50), but cookie-dependent `restore_path` must wait for `cdp.connect`, yielding worse total post-boot latency and wall time than concurrent `/signin`. |

## Clean 4-Way Interleaved Results (`w = 8`, `n = 5`, exclusive host)

Host verification: `0` external `qemu-system-aarch64` processes before/after; `59% -> 49%` free memory; `2,470/2,470` executions passed across all 26 runs (`100%` pass rate).

### Wall-Clock Summary

| Variant | Code | Readiness | Warm Min | Warm Med | Warm Mean | Warm P95 | Warm Max | Tests/s | vs `main_signin` |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `main_signin` (A) | `8d72efd` | `ready_path=/signin` | 35.05s | **35.66s** | 37.80s | 44.45s | 46.44s | 2.66/s | — |
| `conc_signin` (B) | `perf/concurrent-restore` | `ready_path=/signin` | 32.46s | **32.89s** | 32.91s | **33.28s** | **33.33s** | **2.89/s** | **`-2.77s` (`-7.8%`)** |
| `main_auth_session` (C) | `8d72efd` | `restore_path=/auth/session` | 35.10s | 35.45s | 36.98s | 41.91s | 43.52s | 2.68/s | `-0.21s` (`-0.6%`) |
| `conc_auth_session` (D) | `perf/concurrent-restore` | `restore_path=/auth/session` | 32.49s | 35.01s | 34.60s | 36.91s | 37.19s | 2.71/s | `-0.65s` (`-1.8%`) |

Paired round-by-round deltas (`conc_signin - main_signin`):
- `r1`: `32.89 - 35.66 = -2.77s`
- `r2`: `33.33 - 46.44 = -13.10s`
- `r3`: `33.09 - 35.33 = -2.24s`
- `r4`: `32.46 - 35.05 = -2.59s`
- `r5`: `32.77 - 36.51 = -3.73s`

**`conc_signin` won 5/5 paired rounds** with remarkably tight variance (`32.46–33.33s`, spread `0.87s` vs `11.39s` on `main_signin`).

Warm `w = 3` (`created = 0`, mislabeled `w3-cold` because Emilia's snapshot cache resides at `pinball/.pinball/snapshots` rather than `.pinball/snapshots`):
- `main_signin`: `68.94s` (`swap_delta = 0.0 MiB`)
- `conc_signin`: **`57.75s`** (`-11.19s` / **`-16.2%`**, `swap_delta = 0.0 MiB`)

*Note on true cold `w = 3` (`created = 18`, `restored = 111`):* An earlier run prior to r3 external host contamination measured `main_signin = 116.20s` and `conc_signin = 109.53s` (`-6.67s` / `-5.7%`, 95/95 passed, `swap_delta = 0.0 MiB`). Its JSON was discarded and not archived because later rounds in that run were contaminated.

### Traced Restore Latency & Sub-Spans (`w = 8`, `n = 95` restores each)

| Span / Metric | `main_signin` (wall `48.57s`) | `conc_signin` (wall **`34.05s`**) | `main_auth_session` (wall `38.44s`) | `conc_auth_session` (wall `34.43s`) |
|---|---|---|---|---|
| **Retries** (`restores>0` / total / max) | `22` / **`38`** / `4` | **`0` / `0` / `0`** | `5` / `5` / `1` | **`0` / `0` / `0`** |
| `snapshot.restore` sum | `162.80s` | **`61.86s` (`-62.0%`)** | `83.42s` | `66.92s` |
| `snapshot.restore` p50 / p95 / p99 | `871.9 / 6298.8 / 8489.4ms` | **`402.8 / 1697.4 / 2694.0ms`** | `517.1 / 2015.7 / 3005.0ms` | `406.2 / 1857.6 / 3313.8ms` |
| `vm.boot_rpc` p50 / p95 / p99 | `117.5 / 170.1 / 177.1ms` | `138.0 / 187.4 / 207.0ms` | `139.6 / 236.9 / 335.7ms` | `130.7 / 176.0 / 201.4ms` |
| `guest.ready_check` n / p50 / p95 / p99 | `102` / `133.0 / 1001.5 / 1004.2ms` | `95` / `249.8 / 1560.2 / 2583.4ms` | — | — |
| `guest.restore_check` n / p50 / p95 / p99 | — | — | `99` / `153.4 / 756.4 / 1004.0ms` | `95` / `126.2 / 1012.5 / 1770.4ms` |
| `cdp.version_check` n / p50 / p95 / p99 | `133` / `22.6 / 1001.8 / 1003.3ms` | `95` / `51.9 / 527.9 / 563.8ms` | `100` / `45.9 / 636.9 / 797.0ms` | `95` / `36.8 / 523.6 / 595.3ms` |
| `cdp.connect` n / p50 / p95 / p99 | `116` / `69.3 / 5003.2 / 5006.3ms` | `95` / **`62.7 / 349.9 / 524.8ms`** | `99` / `80.3 / 464.9 / 565.0ms` | `95` / `57.1 / 388.6 / 680.4ms` |
| `cdp.emulate_device` n / p50 / p95 / p99 | `102` / `52.2 / 285.6 / 340.3ms` | `95` / `48.2 / 236.1 / 357.9ms` | `99` / `55.3 / 262.2 / 360.4ms` | `95` / `43.0 / 224.6 / 293.1ms` |
| `post_boot` p50 / p95 / p99 | `715.5 / 6163.9 / 8397.5ms` | **`250.5 / 1560.8 / 2585.0ms`** | `343.9 / 1917.5 / 2896.9ms` | `269.0 / 1749.2 / 3199.9ms` |
| Overlap saved (`sum_sub - post_boot`) | `-1.6ms` p50 (`-9.4ms` mean) | **`+177.1ms` p50 (`+342.6ms` mean)** | `-1.4ms` p50 (`-3.5ms` mean) | `+23.5ms` p50 (`+70.7ms` mean) |
| `browser.close` p50 / p95 / p99 | `3.9 / 13.9 / 28.2ms` | `4.4 / 10.6 / 12.8ms` | `5.0 / 18.9 / 35.5ms` | `5.0 / 12.1 / 14.4ms` |
| `mock.scope` p50 / p95 / p99 | `2.5 / 12.8 / 16.2ms` | `2.9 / 10.8 / 12.6ms` | `3.0 / 8.3 / 10.3ms` | `2.9 / 9.4 / 10.2ms` |
| `test.total` p50 / p95 / p99 / max | `2700.4 / 7879.5 / 12331.7 / 12711.5ms` | **`1934.4 / 5151.9 / 6822.0 / 6853.2ms`** | `2521.6 / 6191.2 / 7460.5 / 7849.2ms` | `2103.7 / 5209.2 / 7081.4 / 7236.4ms` |

## Negative Test Coverage (`validation/restore.spec.mjs`)

16 pure-Node tests (using a fake RFC 6455 CDP WebSocket server, HTTP backend, adapter, and fake Python worker) verify correctness under failure:

1. `connectBrowser`, `ready_check`, and `adapter_check` run concurrently.
2. Authenticated `restore_path` overlaps `emulate_device`, sends browser cookies, and skips `ready_path`.
3. Dead application with responsive Chromium fails and closes all sockets.
4. Unresponsive Chromium with healthy backend fails with CDP error.
5. Invalid restored session (`401`) invalidates branch, attaches sanitized `restore failure`, and closes sockets.
6. Invalid restored session (`500`) invalidates branch, attaches sanitized `restore failure`, and closes sockets.
7. Delayed backend (`503x3`) succeeds without reconnecting healthy Chromium (`wsUpgrades === 1`, `versionRequests === 1`).
8. Delayed Chromium (`503x3`) succeeds without re-polling healthy backend (`readyRequests === 1`).
9. Adapter failure after `connectBrowser` succeeds leaves zero leaked sockets.
10. `restore_path` failure during delayed `emulateMedia` cleans up and reports the restore stage.
11. Fatal browser version mismatch aborts slow `ready_path` promptly with zero post-exit requests.
12. Recovered CDP transient failure (`503x2` then `200`) does not mask `ready_path` timeout on cached branch invalidation.
13. Recovered CDP transient failure (`503x1` then `200`) does not mask `restore_path` `401` failure on cached branch invalidation.
14. Stalled `emulateMedia` after all siblings succeed enforces shared deadline promptly and closes sockets.
15. Stalled `newCDPSession` (`Target.attachToTarget`) after all siblings succeed enforces shared deadline promptly and closes sockets.
16. Stalled CDP emulation command (`Emulation.setDeviceMetricsOverride`) after all siblings succeed enforces shared deadline promptly and closes sockets.

## Verdict & Recommendation

- **Ship `perf/concurrent-restore` (concurrent DAG + independent per-component polling + clean abort/teardown).** It cuts `w = 8` warm median **`35.66s -> 32.89s` (`-7.8%`, 5/5 rounds)**, slashes p95 **`44.45s -> 33.28s`**, cuts `snapshot.restore` p50 **`871.9ms -> 402.8ms`** and cumulative time **`-62.0%`**, saves **`+177.1ms` p50 / `+342.6ms` mean** per restore via overlap, and eliminates all cascading reconnect retries (`38 -> 0`).
- **Keep Emilia's default `ready_path = "/signin"`. Do NOT switch to `restore_path = "/auth/session"`.** Even though `/auth/session` is faster in isolation (`126.2ms` vs `249.8ms` p50), waiting for `cdp.connect` to send browser cookies exposes it on the critical path (`post_boot` p50 `269.0ms` vs `250.5ms`, wall median `35.01s` vs `32.89s`).
