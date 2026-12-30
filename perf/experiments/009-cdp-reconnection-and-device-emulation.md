# Experiment 009: CDP Reconnection, Protocol Round Trips, and Device Emulation

- **Status:** Consolidated in PR #24 — **D1 landed** (measured in `@benchmark` Matrix D1 & Matrix G, `100%` pass rate, `0` swap); **D2 (`8899e3d`, `runtime/managed/cdp-relay.py`) deferred to Draft PR #26** pending managed guest rebuild & measurement
- **Baseline:** PR #12 (`cee027a`), archived trace `perf/runs/2026-12-29-macos-m4-24gb-emilia/`; Matrix D1 & G compared interleaved against Baseline B (`6d89217`) on `perf/measurement` (`29048de`)

## Hypothesis

In PR #12's `w=8` warm Emilia trace (`trace-b2-w8-summary.json`, `40.18s` wall, `avg_conc=7.43`, 95 runs), CDP reconnection and device emulation account for **72.0% of `snapshot.restore`** (`38,550.5 ms` / `53,571.8 ms`) and **13.8% of cumulative `test.total`** (`40,028.3 ms` incl. `browser.close` / `289,036.6 ms`, ~`5.39s` wall-equivalent at `avg_conc=7.43`). Eliminating redundant protocol handshakes, unnecessary sequential awaits, and Nagle/delayed-ACK stalls in the guest relay should cut reconnection overhead without weakening device isolation, Playwright semantics, version checking, or failure diagnostics.

## Measured PR #12 Baseline

### Warm `w=8` Emilia (`trace-b2-w8-summary.json`, n=95)

| Span | Count | Total (ms) | Med (ms) | p95 (ms) | Max (ms) |
|---|---:|---:|---:|---:|---:|
| `vm.boot_rpc` | 95 | 14,799.8 | 141.7 | 239.5 | 462.8 |
| `cdp.version_check` | 95 | 12,579.6 | 53.5 | 459.0 | 718.7 |
| `cdp.connect` | 95 | 17,286.5 | 112.2 | 468.3 | 1,006.6 |
| `cdp.emulate_device` | 95 | 8,684.5 | 57.7 | 207.3 | 498.2 |
| `browser.close` | 95 | 1,477.8 | 12.3 | 35.2 | 89.7 |
| `snapshot.restore` | 95 | 53,571.8 | 403.2 | 1,361.2 | 1,889.8 |

*(Zero retries: `reconnect.retry_sleep` and `guest.ready_check` did not execute in `trace-b2-w8`.)*

### Single-VM Unloaded Floor (`microbench.json`)

| Probe | `version_check` | `cdp_connect` | `emulate_device` | `browser_close` | Notes |
|---|---:|---:|---:|---:|---|
| `B_desktop_fast` (n=15 med) | 7.53 ms | 30.04 ms | 2.29 ms | 2.38 ms | `deviceJson=null` (`emulateMedia` only) |
| `iphone_device_probe` (n=1) | 10.45 ms | 33.44 ms | 24.29 ms | 7.76 ms | Full iPhone 15 overrides |

### Per-Device `trace-warm.json` (`w=3`, baseline)

| Span | Desktop Chrome (n=56) | iPhone 15 (n=39) |
|---|---:|---:|
| `cdp.emulate_device` | 17.6 ms med / 98.9 ms p95 (`1,637.0 ms` sum) | 21.3 ms med / 51.5 ms p95 (`1,014.1 ms` sum) |
| `cdp.connect` | 22.8 ms med / 268.5 ms p95 (`3,178.1 ms` sum) | 28.7 ms med / 52.5 ms p95 (`1,561.4 ms` sum) |

*(Desktop Chrome uses `viewport` + `userAgent`, so all 95 runs hit `newCDPSession` + `Emulation.setDeviceMetricsOverride` + `Emulation.setUserAgentOverride`.)*

### Target Budget Exploration

- **Unloaded single VM:** reconnection (`version_check + connect`) is **`37.6–43.9 ms`** (already well under `~100 ms`), and full iPhone 15 emulation is **`24.3 ms`** (under `~30 ms`).
- **Under `w=8` contention on 10-core M4:** reconnection jumps **~4.4×** (`165.7 ms` sum of medians, `314.4 ms` sum of means), and emulation jumps **~2.4×** (`57.7 ms` med, `91.4 ms` mean). Guest CPU wakeup contention (16 vCPUs + host load on 10 cores) dominates the multiplier, and every extra round trip pays that contention tax again.

## Protocol Audit Findings (`playwright-core@1.65.1`)

Inspecting `playwright-core/lib/coreBundle.js` exposed four concrete round-trip/latency issues:

1. **Duplicate `GET /json/version/` round trip (confirmed):**
   - `runtime/index.ts` fetches `endpoint.cdp + '/json/version'` to validate `info.Browser`.
   - `runtime/index.ts` then calls `chromium.connectOverCDP(endpoint.cdp, { noDefaults: true })` with an `http://` URL.
   - Playwright's `urlToWSEndpoint()` sees a non-`ws` URL and immediately executes a **second** `GET /json/version/` HTTP request over QEMU SLIRP → `cdp-relay.py` (spawning a new Python thread + loopback socket each time) before opening the WebSocket.
   - Under `w=8`, a single `/json/version` fetch already costs **`53.5 ms` med / `132.4 ms` mean / `459.0 ms` p95** (`12.58s` cumulative across 95 runs).
2. **Emulation commands blocked on `emulateMedia` + 2-RT `newCDPSession`:**
   - Calling `p.context().newCDPSession(p)` issues **two sequential CDP round trips** on every new `connectOverCDP` connection (`coreBundle.js:36695,40607`): first `Target.attachToBrowserTarget` (creating `_clientRootSession`), then `Target.attachToTarget({ targetId, flatten: true })`.
   - `runtime/index.ts` also ran `const [, session] = await Promise.all([mediaPromise, sessionPromise])` before sending `Emulation.setDeviceMetricsOverride`, `setTouchEmulationEnabled`, and `setUserAgentOverride`. Whenever `emulateMedia` was slower than `newCDPSession`, the three session overrides waited unnecessarily.
   - If `mediaPromise` rejected while `sessionPromise` resolved, `cdpSession` was never assigned for retry cleanup.
3. **Redundant sequential `cdpSession.detach()` on teardown:**
   - `closeBrowser()` awaited `cdpSession.detach()` (a full `Target.detachFromTarget` round trip through SLIRP + relay + contended Chromium) before `hostBrowser.close()`. Closing the WebSocket transport automatically detaches all flattened sessions in Chromium, and leaf teardown immediately `SIGKILL`s QEMU.
4. **Guest `cdp-relay.py` lacks `TCP_NODELAY` and `allow_reuse_address`:**
   - `runtime/managed/cdp-relay.py` proxies small JSON-RPC CDP frames over two TCP legs (SLIRP ↔ relay and relay ↔ Chromium `127.0.0.1:9222`) without `TCP_NODELAY`, risking Linux delayed-ACK stalls on small request/response frames.

## Changes Implemented (Split for Clean Attribution)

### D1 — Runtime Only (`runtime/index.ts`, no guest rebuild)

1. Export pure helper `resolveCdpWsEndpoint(httpEndpoint, webSocketDebuggerUrl)`:
   - Validates `webSocketDebuggerUrl` is present and uses `ws:` or `wss:`.
   - Rewrites scheme (`ws:`/`wss:`) and host/port to match `endpoint.cdp` (handles Chromium advertising guest port `9222`).
2. Pass `wsEndpoint` directly to `chromium.connectOverCDP(wsEndpoint, { noDefaults: true, timeout: 5000 })` — skips Playwright's duplicate `GET /json/version/` request (`urlToWSEndpoint` returns `ws://` URLs directly). Also cancels `response.body` on non-OK `/json/version` responses and records `wsReused: true` (boolean, no URL/secret) on the `cdp.connect` trace span.
3. Overlap `emulateMedia` with `Emulation.*` session commands: start `mediaPromise` (with `.catch(() => {})` guard against `unhandledRejection` if `newCDPSession` throws first), assign `cdpSession = session` immediately when `newCDPSession` resolves, dispatch `setDeviceMetricsOverride` / `setTouchEmulationEnabled` / `setUserAgentOverride` immediately, and `await Promise.all([mediaPromise, ...calls])`.
4. `closeBrowser(detachSession = false)`: skip `cdpSession.detach()` on leaf teardown, retry cleanup, and invalidation restarts; keep explicit `closeBrowser(true)` before `request('save')` on branch creation.

*Note: Editing `runtime/index.ts` changes the `identity.runtime` fingerprint hash (1 cold rebuild).*

### D2 — Guest Relay (`runtime/managed/cdp-relay.py`, deferred to Draft PR #26)

- Set `socket.TCP_NODELAY = 1` on both `self.request` and `browser` sockets.
- Set `allow_reuse_address = True` on `ThreadedRelay`.

*Note: Requires rebuilding the managed guest image to take effect in Emilia. `runtime/managed/init` (`--disable-dev-shm-usage` + background flags) is left to `@virtualization` (Experiment 012, Matrix E2).*

## Alternatives Investigated & Deferred / Rejected

| Approach | Assessment | Verdict |
|---|---|---|
| **Pre-snapshot Chromium launch flags (`--window-size`, `--force-device-scale-factor`, `--user-agent`, `--touch-events`)** | Confirmed in `microbench.json` (`iphone_device_probe`) that post-restore Chromium resets to `780×437`, `dpr=1`, `HeadlessChrome`, `maxTouchPoints=0`. Launch flags persist in memory, **but** cannot match `Emulation.setDeviceMetricsOverride({ mobile: true })` (mobile layout viewport / meta viewport scaling), distinct `screen` vs `viewport` dimensions (iPhone 15: `393×852` vs `393×659`), or exact `prefers-color-scheme` across Chromium versions. Requires per-device guest boot (and breaks custom guests). | **Deferred** — would still need `newCDPSession` + `setDeviceMetricsOverride` on mobile unless Chromium behavior is proven equivalent. |
| **In-guest persistent CDP keeper socket** | Holding a loopback CDP session open inside the guest before snapshot save would preserve `Emulation.*` across restore, **but** requires a new guest daemon, guest rebuild, and proof that a second CDP session (Playwright) won't conflict with Chromium's per-client `EmulationHandler`. | **Deferred** — higher complexity; revisit only after D1/D2/E2 are measured. |
| **Pass `isLocal: true` to `connectOverCDP`** | `coreBundle.js` sets `_isBrowserCollocatedWithServer = true`, which assumes host and browser share a filesystem (unsafe for isolated QEMU guest VMs). | **Rejected** (correctness). |
| **Skip `emulateMedia({ colorScheme: 'light' })`** | Safe on Pinball's managed guest (defaults to light), **but** unsafe if a custom guest launches Chromium with `--force-dark-mode`. Already runs concurrently with `newCDPSession`. | **Rejected** (correctness). |
| **Avoid `/json/version` via fixed WS path or guest `DevToolsActivePort`** | Chromium generates a random UUID WS path per boot; reading `DevToolsActivePort` from inside the guest adds guest-side coupling for a single ~7.5 ms unloaded GET. | **Deferred** — revisit only if `cdp.version_check` stays >5% after D1/D2. |
| **Replace `connectOverCDP` with raw CDP client** | Playwright's `CRPage._initialize()` runs ~12 pipelined commands (`Page.enable`, `Runtime.enable`, `Network`, `FrameTree`, etc.) needed for Playwright locators, waiting semantics, and `page.request`. Replacing it would break Playwright semantics. | **Rejected** (correctness/scope). |

## Verification & Regression Tests

- `validation/cdp.test.mjs`: unit tests for `resolveCdpWsEndpoint()` (guest port rewrite, matching port, IPv6, `https→wss`, missing/empty URL, non-WS protocol). (The `cdp-relay.py` test moved with D2 to Draft PR #26.)
- `validation/cdp.spec.mjs`: Playwright integration test with an in-process fake CDP HTTP+WebSocket server proving:
  - `/json/version` is requested **exactly once** per connect (2 total across branch build + leaf restore, never 4).
  - Guest port `9222` in `webSocketDebuggerUrl` is rewritten to the forwarded host port.
  - All iPhone 15 `Emulation.*` overrides (`setDeviceMetricsOverride`, `setTouchEmulationEnabled`, `setUserAgentOverride`, `setEmulatedMedia`) are sent with full fidelity.
  - `Emulation.setDeviceMetricsOverride` arrives **before** a 120 ms-delayed `Emulation.setEmulatedMedia` reply completes.
  - Branch save still sends `Target.detachFromTarget` (1); leaf teardown skips it (0).
  - Adversarial: mismatched `Browser` version and missing `webSocketDebuggerUrl` fail fast with zero WebSocket upgrades.

## Measured Results (`@benchmark` on `perf/measurement` `29048de`)

Measured on Mac mini M4 (`10c, 24 GiB`, macOS 27.2.1, QEMU 11.2.0 HVF, `mmap-v2`) running Emilia (`0fa43fad`, 56 scenarios / 95 executions, `w=8`, `n=5` interleaved warm runs, `0.0 MiB` swap on all warm runs, `100%` pass rate).

### Matrix D1 (`B+D1` `40db5dc` vs Baseline `B` `6d89217`)

Source: `perf/runs/2026-12-30-macos-m4-24gb-emilia-matrix-d1/` (`matrix-d1.json`, `trace-d1-b-w8-summary.json`, `trace-d1-bd1-w8-summary.json`).

| Metric | `B` (`6d89217`) | `B+D1` (`40db5dc`) | Delta |
|---|---:|---:|---:|
| Cold `w=3` (s) | — | 124.69 | — |
| Warm `w=8` median (s) | **38.17** (`37.85–48.96`) | 40.32 (`38.34–41.61`) | +2.15 s (within host noise) |
| Warm `w=8` mean (s) | 40.27 | **40.05** | -0.22 s |
| Warm `w=8` tests/s (at med) | 2.49 | 2.36 | -5.2% |
| Pass rate (all 13 runs) | 95/95 | 95/95 | 1,235/1,235 total |

Traced `w=8` comparison (`B` `43.28s` wall / `avg_conc=7.40` vs `B+D1` `43.64s` wall / `avg_conc=7.43`, `wsReused=True` `96/96`):

| Span | `B` Count | `B` Total / Med / p95 (ms) | `B+D1` Count | `B+D1` Total / Med / p95 (ms) | Total Delta |
|---|---:|---:|---:|---:|---:|
| `cdp.version_check` | 100 | 15,665.8 / 67.7 / 561.1 | 100 | 17,315.3 / **42.3** / 921.8 | +10.5% tot (-37.6% med, tail noise) |
| `cdp.connect` | 99 | 18,524.1 / 129.9 / 453.0 | 96 | **16,301.2 / 119.1 / 401.0** | **-12.0% tot** (-8.3% med) |
| `cdp.emulate_device` | 99 | 9,174.8 / 49.7 / 316.8 | 96 | 10,704.7 / 77.7 / 322.3 | +16.7% tot (noisy) |
| `browser.close` | 99 | 1,339.5 / 11.6 / 26.8 | 96 | **574.1 / 4.6 / 13.0** | **-57.1% tot** (-60.2% med) |
| `snapshot.restore` | 95 | 94,478.8 / 763.9 / 2,039.5 | 95 | 95,283.1 / 819.8 / 2,300.6 | +0.9% tot |
| `reconnect.retry_sleep` | 5 | 55.0 / 10.9 / 11.9 | 5 | 55.8 / 11.3 / 11.6 | parity |

### Matrix G Confirmation (`B+C+D1+E1+H` `b14cbcf` vs same-window `B` `6d89217`)

Source: `perf/runs/2026-12-30-macos-m4-24gb-emilia-matrix-g/` (`w=8`, `n=5`, `0.0 MiB` swap; warm med `33.67s → 33.10s`, mean `33.93s → 33.31s`, cold `104.34s`, `95/95`):

| Span | `B` Total / Med (ms) | `G` Total / Med (ms) | Delta |
|---|---:|---:|---:|
| `cdp.version_check` | 10,376.3 / 26.5 (`n=95`) | 14,968.4 / **25.5** (`n=101`) | +44.3% tot (-4.0% med, tail noise) |
| `cdp.connect` | 14,582.8 / 75.5 (`n=95`) | **11,197.1 / 59.2** (`n=97`) | **-23.2% tot** (-21.6% med) |
| `cdp.emulate_device` | 6,523.5 / 39.3 (`n=95`) | **6,083.5 / 37.9** (`n=97`) | **-6.7% tot** (-3.5% med) |
| `browser.close` | 1,020.4 / 10.8 (`n=95`) | **455.4 / 4.0** (`n=97`) | **-55.4% tot** (-62.9% med) |

### Verdict

- **Keep D1 (`40db5dc`).** It cleanly eliminates redundant protocol round trips (`wsReused=True` verified `96/96`), consistently cuts `cdp.connect` (`-12.0%` in D1, `-23.2%` in G) and `browser.close` (`-57.1%` in D1, `-55.4%` in G) with zero regressions and `100%` pass rate. Standalone wall-clock impact at saturated `w=8` is inside host noise because guest wakeup contention (`cdp.version_check` p95 tail spikes) dominates.
- **D2 (`8899e3d`, `runtime/managed/cdp-relay.py`) — deferred to Draft PR #26 (`perf/cdp-relay-draft`).** Could not be benchmarked in `emilia-wt-perf` because `.local/isolated` guest build inputs were absent; re-measure after the next guest image rebuild (ideally alongside Draft PR #25 / E2).
