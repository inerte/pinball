# Experiment 007: Default Concurrent Assertions (`state` Flat Parallel, `expect` Waves)

- **Status:** Implemented on `perf/assertions` (PR #20, rebased onto `e18f922`); **measured on synthetic `1..250` (`6.58×` aggregate) and Emilia migrated suite (`1,330/1,330` passed, 0 flakes, 5/5 interleaved warm rounds won, `-1.86s` / `-5.4%` med)**
- **Branch:** `perf/assertions` vs `main` (`e18f922`)
- **Files:** `src/semantics.rs`, `src/backend.rs`, `runtime/index.ts`, `validation/assertions.spec.mjs`, `validation/verify.py`, `.github/workflows/ci.yml`, `perf/scripts/bench_assertions.spec.mjs`, `docs/guide.md`, `docs/architecture.md`, `skills/pinball/SKILL.md`

## Product Decision & Critique of Earlier PR #20 Design

Earlier PR #20 (`98d5e81`) introduced compiler-planned `polled` / `unpolled` / `barrier` waves plus wave-local read deduplication (`readCache`). Critical review against Pinball's language goals and Emilia's actual tests (`origin/main`: 271 ops, 23 states, 67 multi-check `expect` blocks) surfaced three issues:

1. **Nested-state barriers were unnecessary overhead:** Mixed nested `state`s (like `signed-in-shell` inside `chat-page`) forced up to 5 sequential waves in PR #20.
2. **`state` was doing double duty (wait + assert):** 19 of 23 Emilia `state` definitions contained `compare.timeout` observations (`page-title`, `page-path`, `onboarding-open`, `authenticated-session`, etc.) followed by instant `browser.visible` checks (`onboarding-step-one-visible`, `bottom-nav-insights-visible`, `no-alert-banner`). Authors relied on sequential execution after click-triggered navigations (`sign-in`, `skip-onboarding`, `follow ... in the More menu`).
3. **Unsafe automatic deduplication:** PR #20's wave-local `readCache` scored **`0 / 1,971` dedupe hits** on Emilia and could mask changing values or HTTP side effects across repeated reads (cookies, DB/FS state, changing DOM).

## Final Design (No New Syntax or Switches)

1. **`state` — Strictly flat `t = 0` parallel; `compare.timeout` forbidden (`STATE_TIMEOUT`):**
   - `src/semantics.rs` rejects any `state` that calls (directly or transitively) an observation with polling `compare.timeout` (positive number or parameter slot). Transport-level `read.timeout` (e.g. `http.read` socket timeout) remains allowed.
   - All checks inside a `state`, nested reusable `state`, or multi-line `state` block start concurrently at `t = 0` in a single `Promise.allSettled()` call.
   - Async transitions are waited for in an `expect` step immediately before invoking `state` (`[A(wait), state]`).
2. **`expect` — `[A, B, C(wait), D]` parallel waves:**
   - Partition consecutive checks left-to-right: leading instant checks + consecutive waiting checks (`compare.timeout > 0`) start together in parallel at `t = 0`.
   - Any instant check written *after* a waiting check begins the next parallel wave once the preceding wait(s) settle (so negative checks like `no-alert-banner` inspect the settled state rather than passing vacuously on a pre-transition page).
   - Later waves still run even when an earlier wave fails, and all failures are reported in deterministic depth-first source order regardless of completion order.
   - Bare `Check[]` arrays run concurrently by default; `setup`, `do`, and `remember` remain strictly sequential inside `sequence()`.
3. **Deadline-bounded `AbortController` polling (zero leaked observations):**
   - Replaces `expect.poll` inside `observe()` with a deadline-bounded loop (`[50, 100, 150, 250]` ms) that aborts in-flight HTTP, guest-adapter, and mock-control requests on timeout and awaits `inFlight` settlement before returning so nothing leaks into subsequent actions, tests, or snapshots.
   - Honors explicit `http.read` `timeout > 1000ms` within a larger `compare.timeout` (never clamps `http.read` to 1000ms).
4. **Deduplication intentionally deferred:**
   - Removed `ReadCache`, `canonicalJson`, `readCached`, `dedupe: true`, and `wave_has_duplicate_reads`. Repeated identical reads always execute independently.
5. **Non-simultaneity caveat:**
   - Independently satisfied eventual assertions do not prove that all conditions were simultaneously true at a single instant.

## OS Socket Backlog Finding (`kern.ipc.somaxconn = 128`) & Per-Origin Bound

During the `n = 250` synthetic HTTP benchmark, an unbounded cold burst failed **`121 / 250`** requests with `ECONNRESET` on **both** Node `fetch()` and Playwright `page.request.fetch()` (rounds 2–3 with warm keep-alive sockets passed `0 / 250`). macOS caps `kern.ipc.somaxconn = 128`.

Isolated probes on macOS M4:

| Transport / Limit | Cold `n=250` | Warm `n=250` | Failures |
|---|---:|---:|---:|
| Unbounded HTTP (`fetch` / `page.request.fetch`) | failed | passed | **121 / 250 cold** |
| HTTP semaphore `16` | 136.2ms | 128.3ms | 0 / 250 |
| HTTP semaphore `32` | 75.6ms | 81.0ms | 0 / 250 |
| **HTTP semaphore `64` (selected)** | **55.0ms** | **41.9ms** | **0 / 250** |
| HTTP semaphore `96` | 41.8ms | 34.2ms | 0 / 250 |
| HTTP semaphore `128` | 37.0ms | 22.9ms | 0 / 250 |
| Chromium CDP `getByTestId` (unbounded) | 46.9ms | — | 0 / 250 |
| Chromium CDP `getByRole` (unbounded) | 207.0ms | — | 0 / 250 |

`runtime/index.ts` applies a signal-aware per-origin semaphore **only at the socket transport layer** (`64` for `http.read`, `16` for `guestOperation` and `mockControl`; browser CDP checks remain unbounded). Queued waiters abort immediately on deadline and transfer slots directly on release so active count never exceeds the limit.

## Synthetic Scaling Results (`1, 5, 10, 25, 50, 100, 250`)

5 samples per point, 5ms simulated HTTP latency, real Chromium headless (`perf/scripts/bench_assertions.spec.mjs`, saved in [synthetic_scaling.json](../runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/synthetic_scaling.json)). Aggregate median sum: **`10,548.27ms → 1,601.96ms` (`6.58×` speedup)**.

| Workload | `n=1` | `n=5` | `n=10` | `n=25` | `n=50` | `n=100` | `n=250` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `http_distinct` (seq → par) | 6.50 → 6.33 (1.03×) | 29.96 → 6.63 (4.52×) | 59.37 → 7.02 (8.46×) | 144.11 → 8.19 (17.60×) | 287.60 → 10.27 (28.00×) | 570.92 → 20.57 (27.75×) | 1411.51 → 43.95 (**32.12×**) |
| `http_mixed_state` (seq → par) | — | 30.18 → 12.50 (2.41×) | 58.73 → 13.01 (4.51×) | 148.95 → 15.22 (9.79×) | 290.57 → 18.95 (15.33×) | 566.62 → 30.56 (18.54×) | 1441.60 → 62.59 (**23.03×**) |
| `http_mixed_state` vs PR #20 3-wave | — | 18.53 → 12.50 (**1.48×**) | 18.04 → 13.01 (**1.39×**) | 20.35 → 15.22 (**1.34×**) | 22.47 → 18.95 (**1.19×**) | 34.61 → 30.56 (**1.13×**) | 59.98 → 62.59 (0.96×) |
| `http_nested_state` (seq → flat par) | — | 30.48 → 6.72 (4.54×) | 59.59 → 7.54 (7.90×) | 144.13 → 9.93 (14.51×) | 290.56 → 12.61 (23.04×) | 575.08 → 25.38 (22.66×) | 1406.67 → 54.17 (**25.97×**) |
| `http_failing_polled` (120ms timeout) | 123.18 → 123.92 | 613.48 → 125.45 (**4.89×**) | 1231.80 → 123.95 (**9.94×**) | — → 125.33 | — → 128.48 | — | — |
| `http_failing_immediate`* | 6.40 → 6.38 | 6.08 → 7.24 | 6.10 → 7.86 | 6.12 → 11.13 | 5.39 → 16.49 | 6.64 → 31.73 | 7.62 → 73.68 |
| `browser_visible_role` | 1.85 → 1.48 (1.25×) | 7.85 → 3.96 (1.98×) | 12.49 → 6.99 (1.79×) | 21.05 → 14.87 (1.42×) | 40.49 → 30.30 (1.34×) | 84.48 → 59.76 (1.41×) | 208.86 → 149.40 (1.40×) |
| `browser_visible_testid` | 0.72 → 0.66 (1.09×) | 2.41 → 1.48 (1.63×) | 6.26 → 2.96 (2.11×) | 11.40 → 6.57 (1.74×) | 22.75 → 12.80 (1.78×) | 45.67 → 26.57 (1.72×) | 112.40 → 65.67 (1.71×) |
| `browser_mixed_state` | — | 2.05 → 1.76 (1.16×) | 4.66 → 3.28 (1.42×) | 11.42 → 9.48 (1.20×) | 22.96 → 18.62 (1.23×) | 47.38 → 37.92 (1.25×) | 114.75 → 93.13 (1.23×) |
| `browser_nested_state` (flat par) | — | 2.47 → 1.80 (1.37×) | 4.62 → 3.61 (1.28×) | 11.37 → 8.21 (1.38×) | 22.61 → 17.40 (1.30×) | 46.43 → 35.78 (1.30×) | 112.93 → 87.53 (1.29×) |

*\*In `http_failing_immediate`, sequential `sequence()` aborts on the first failure (1 request), whereas concurrent `verify()` collects **all `n` failures** (`0.29ms/check` at `n=250`).*

## Emilia Interleaved Benchmark (`main` `e18f922` vs `perf/assertions`)

Unmodified Emilia `origin/main` (`5b194168`) was cleanly rejected by `pinball check`:

```text
{"code":"STATE_TIMEOUT","message":"semantics/channels.toml:53:1: state admin-email-thread-any-page cannot call polled observation page-title (compare.timeout is not allowed inside state; wait in an expect step before state)"}
```

For an apples-to-apples benchmark (zero Emilia production code modified), we migrated **only** `pinball/` inside a temporary detached Emilia worktree (19 test/semantic files, `+165 / -67` lines, plus `expect Development Login is ready` before `state I am on Sign in` for the async `developmentLoginReady` mount flag). Both variants passed `100%` of runs (**`1,330 / 1,330`**, `0` failures, `0` flakes, **`0.0 MiB` swap delta** on every run, quiescent host window).

| Variant | Cold `w=3` | Warm `w=8` Runs (`n=5`) | Warm Med | Mean | P95 | Tests/s |
|---|---:|---|---:|---:|---:|---:|
| `main` (`e18f922`) | 103.02s | 35.49, 33.92, 33.81, 34.34, 34.36s | **34.34s** | 34.38s | 35.26s | 2.77/s |
| **`assertions` (PR #20)** | **101.95s** | **32.68, 32.20, 32.49, 32.42, 32.78s** | **32.48s** | **32.51s** | **32.76s** | **2.92/s** |
| **Delta** | **-1.08s (-1.0%)** | **Won 5 / 5 rounds (zero overlap)** | **-1.86s (-5.4%)** | **-1.87s (-5.4%)** | **-2.50s (-7.1%)** | **+5.4%** |

- Per-test medians dropped from `2,127–2,283ms` to **`1,912–2,082ms` (`~-13%`)**; max test duration dropped from `7,762–7,893ms` to **`7,084–7,260ms`**.
- Traced `w=8` (`main` `34.79s` vs `assertions` `42.05s` — the single traced `assertions` run saw a transient `snapshot.restore` spike from `69.8s → 128.4s` cum):
  - **`step.verify` cumulative:** `141,251ms → 108,014ms` (**`-33.2s` / `-23.5%`**)
  - **`step.verify` median:** `96.08ms → 57.64ms` (**`-40.0%`**)
  - **`step.verify` count:** `585 → 428` (removed nested mixed-state wrapper spans)
  - **`step.observe` cumulative:** `121,023ms → 212,916ms` (expected when overlapping checks share 2 guest vCPUs / single Chromium renderer thread; wall-clock `step.verify` shrinks while summed leaf span time increases)
- Full report: [runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/report.md](../runs/2026-12-30-macos-m4-24gb-emilia-concurrent-assertions/report.md)

## Verification

- `cargo fmt --check`, `cargo test --locked` (**28/28**, incl. `STATE_TIMEOUT` direct/transitive/parameterized tests + `read.timeout` allowed + `backend::tests` source-map accuracy)
- `cargo build --locked` & `cargo build --release --locked`
- `node runtime/scripts/build.mjs` (`runtime/index.js` rebuilt & unstaged)
- `python3 validation/verify.py` (incl. `STATE_TIMEOUT` JSON diagnostic check)
- `pnpm exec playwright test validation/assertions.spec.mjs validation/flush.spec.mjs validation/http.spec.mjs validation/remember.spec.mjs validation/correctness.spec.mjs validation/cdp.spec.mjs` (**25/25** incl. 13 adversarial tests in `assertions.spec.mjs`: `[A, B, C(wait), D]` waves, 3-wave source ordering, 10-wait single wave, 3-level flat `state`, transient/disappearing elements, `AbortController` zero-leak timeout across HTTP/SQLite/mock, `http.read` timeout > 1000ms, no unsafe dedupe across HTTP/SQLite/FS/DOM, all adapters, `n=100`/`n=250`, cold `n=250` HTTP burst + queued guest abort, sequential `sequence()`, and real Chromium DOM transitions)
- `node --test validation/devices.test.mjs validation/cdp.test.mjs`
- `python3 validation/physical/cache-test.py` & `python3 validation/physical/guest-adapter-test.py`
- `python3 perf/scripts/leaderboard.py --check`
