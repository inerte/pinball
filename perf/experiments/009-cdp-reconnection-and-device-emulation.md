# Experiment 009: CDP Reconnection, Protocol Round Trips, and Device Emulation

- **Status:** Implemented on `perf/cdp` (split into `D1` runtime + `D2` guest relay) — **pending `@benchmark` Matrix D measurement**
- **Baseline:** PR #12 (`cee027a`), archived trace `perf/runs/2026-12-29-macos-m4-24gb-emilia/`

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

### D2 — Guest Relay (`runtime/managed/cdp-relay.py`, requires guest rebuild)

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

- `validation/cdp.test.mjs`: unit tests for `resolveCdpWsEndpoint()` (guest port rewrite, matching port, IPv6, `https→wss`, missing/empty URL, non-WS protocol) and `runtime/managed/cdp-relay.py` (`TCP_NODELAY` + `allow_reuse_address`).
- `validation/cdp.spec.mjs`: Playwright integration test with an in-process fake CDP HTTP+WebSocket server proving:
  - `/json/version` is requested **exactly once** per connect (2 total across branch build + leaf restore, never 4).
  - Guest port `9222` in `webSocketDebuggerUrl` is rewritten to the forwarded host port.
  - All iPhone 15 `Emulation.*` overrides (`setDeviceMetricsOverride`, `setTouchEmulationEnabled`, `setUserAgentOverride`, `setEmulatedMedia`) are sent with full fidelity.
  - `Emulation.setDeviceMetricsOverride` arrives **before** a 120 ms-delayed `Emulation.setEmulatedMedia` reply completes.
  - Branch save still sends `Target.detachFromTarget` (1); leaf teardown skips it (0).
  - Adversarial: mismatched `Browser` version and missing `webSocketDebuggerUrl` fail fast with zero WebSocket upgrades.

## Pending Measurements (`@benchmark` Matrix D)

All full-suite Emilia numbers for D1 and D2 are **pending `@benchmark`**. No projected gains are recorded as measured results.
- **D1:** Compare against Baseline B on `w=8` (1 cold rebuild + 5+ warm interleaved runs + 1 traced `w=8`). Key spans: `cdp.version_check`, `cdp.connect`, `cdp.emulate_device`, `browser.close`, `snapshot.restore`, `wall_s`, `tests_per_sec`, `pass_rate`. Note: `perf/scripts/microbench_cdp.mjs` calls `chromium.connectOverCDP` directly rather than `runtime/index.ts`, so screen D1 using a traced Pinball run rather than `microbench_cdp.mjs`.
- **D2:** Rebuild managed guest image with updated `runtime/managed/cdp-relay.py` and compare D1+D2 vs D1 (same metrics; can be batched alongside Matrix E2 if isolated attribution isn't required, though separate runs are preferred).
