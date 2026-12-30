# Integrated `main` (`91217fd`) Authoritative Baseline vs `cee027a`

- **Date:** 2026-12-30 (`15:15–15:34Z`)
- **Consolidated `main` commit:** `91217fd57b22c71145bb5567e8cb4eecf6467791` (includes PRs `#23`, `#21` E1 without `cache.no-flush=on`/E2, `#24` D1 without D2, `#22`, `#18` zero-padded filenames + docs only, `#19`; PR `#20` left open; Draft PR `#25` E2 & Draft PR `#26` D2 split out)
- **Previous baseline commit:** `cee027aa78fd93c5bd7f28ccd2027298679226d1` (PR #12)
- **Workload:** Emilia `0fa43fad` (56 scenarios, 95 executions: 56 Desktop Chrome + 39 iPhone 15, 9 branches / 18 device-isolated snapshots; zero Emilia production changes)
- **Pass rate:** **`1,520/1,520` passed (`100.00%`, 0 failures, 0 retries, 0 flakes)**

## Host Telemetry & Background Load Disclosure

> [!IMPORTANT]
> During this daytime exclusive Pinball benchmark window, an external host process (`Baldur's Gate 3.app`, PID `98148`) was continuously consuming **`390.7%` CPU (`2.2 GiB` RSS)** before the run and **`361.1%` CPU (`1.3 GiB` RSS)** after (~3.8 of 10 M4 cores). Absolute wall-clock times for **both** variants are therefore substantially higher than overnight quiescent runs (`~34s`), which is why **interleaved same-window comparison** is reported here.

| Metric | Before Window (`15:15Z`) | After Window (`15:31Z`) |
|---|---:|---:|
| System memory free % | 41% | 48% |
| Host swap used / total | `1,065.5 / 2,048.0 MiB` | `3,457.25 / 4,096.0 MiB` |
| Free disk (`/`) | `77 GiB` | `53 GiB` |
| Top external CPU | `390.7%` (`Baldur's Gate 3.app`) | `361.1%` (`Baldur's Gate 3.app`) |

## Summary (`w=3` Cold/Warm + `w=8` Interleaved `n=5`)

| Variant | Config | Cold (s) | Warm Min (s) | Warm Med (s) | Warm Mean (s) | Warm Max (s) | Tests/s (med) | Swap Δ (warm) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `prev` (`cee027a`) | `w=8`, `n=5` | `151.16` | `51.06` | `53.20` | `55.72` | `67.25` | `1.79` | r1 `+638.2`, r2–r5 `0.0 MiB` |
| **`main` (`91217fd`)** | `w=8`, `n=5` | `160.94` | **`50.71`** | **`53.02`** | `55.98` | **`67.20`** | `1.79` | **`0.0 MiB` all 5 rounds** |
| **`main` (`91217fd`)** | `w=3`, `n=2` | `160.94` | `74.81` | **`76.79`** | `76.79` | `78.77` | `1.24` | r1 `-88.0`, r2 `0.0 MiB` |

## Per-Round Interleaved Results (`w=8`)

| Run | Wall (s) | Test Med (ms) | p95 (ms) | Max (ms) | Swap Δ (MiB) | QEMU RSS Max (MiB) | Pass |
|---|---:|---:|---:|---:|---:|---:|---:|
| `prev-w3-cold` | 151.16 | 3,540 | 15,302 | 19,694 | +735.1 | 2,821 | 95/95 |
| `main-w3-cold` | 160.94 | 3,795 | 16,480 | 21,532 | +1,026.4 | 2,824 | 95/95 |
| `prev-w8-warm-r1` | 67.25 | 4,448 | 11,266 | 13,846 | +638.2 | 4,773 | 95/95 |
| `main-w8-warm-r1` | 67.20 | 4,796 | 10,990 | 13,918 | 0.0 | 5,000 | 95/95 |
| `main-w8-warm-r2` | 56.35 | 3,992 | 9,056 | 11,587 | 0.0 | 4,937 | 95/95 |
| `prev-w8-warm-r2` | 55.86 | 3,504 | 9,689 | 11,264 | 0.0 | 5,254 | 95/95 |
| `prev-w8-warm-r3` | 53.20 | 3,260 | 9,180 | 10,895 | 0.0 | 5,156 | 95/95 |
| `main-w8-warm-r3` | 52.59 | 3,682 | 8,712 | 10,720 | 0.0 | 5,605 | 95/95 |
| `main-w8-warm-r4` | 53.02 | 3,699 | 8,709 | 10,504 | 0.0 | 5,675 | 95/95 |
| `prev-w8-warm-r4` | 51.25 | 3,027 | 8,733 | 10,387 | 0.0 | 5,510 | 95/95 |
| `prev-w8-warm-r5` | 51.06 | 3,290 | 8,682 | 10,569 | 0.0 | 5,453 | 95/95 |
| `main-w8-warm-r5` | 50.71 | 3,719 | 8,585 | 10,211 | 0.0 | 5,750 | 95/95 |
| `prev-w8-trace` | 66.99 | 3,993 | 13,123 | 27,082 | 0.0 | 6,237 | 95/95 |
| `main-w8-trace` | 55.25 | 3,945 | 8,525 | 13,226 | 0.0 | 5,148 | 95/95 |
| `main-w3-warm-r1` | 78.77 | 1,832 | 5,442 | 6,742 | -88.0 | 2,577 | 95/95 |
| `main-w3-warm-r2` | 74.81 | 1,819 | 5,101 | 6,648 | 0.0 | 2,570 | 95/95 |

## Traced `w=8` Span Breakdown (`prev` `66.99s` vs `main` `55.25s`)

| Span | `prev` (`cee027a`) n / tot / med | `main` (`91217fd`) n / tot / med | Delta |
|---|---:|---:|---|
| `test.total` | 95 / `491,519.7ms` / `3,991.59ms` | 95 / **`399,804.8ms` / `3,941.95ms`** | **`-18.7%` tot** (`-11.74s` wall) |
| `snapshot.restore` | 95 / `199,431.0ms` / `583.65ms` | 95 / **`138,963.5ms`** / `906.39ms` | **`-30.3%` tot** even WITH `ready_check` |
| `qemu.create_overlay` | 95 / `998.6ms` / `10.03ms` | 95 / **`93.7ms` / `0.77ms`** | **`-90.6%` tot (`13.0×` med)** |
| `cdp.connect` | 121 / `147,069.3ms` / `158.39ms` | 102 / **`54,323.0ms` / `111.63ms`** | **`-63.1%` tot (`-29.5%` med)** |
| `reconnect.retry_sleep` | 38 / `414.3ms` / `10.82ms` | 18 / **`203.0ms`** / `10.99ms` | **`-52.6%` retries** |
| `browser.close` | 95 / `2,125.8ms` / `18.89ms` | 95 / **`929.6ms` / `8.09ms`** | **`-56.3%` tot (`-57.2%` med)** |
| `guest.ready_check` | 0 (skipped) | 95 / `29,310.8ms` / `185.12ms` | **Restored for correctness (PR #23)** |
| `cdp.version_check` | 133 / `24,152.8ms` / `34.44ms` | 113 / `24,759.1ms` / `44.58ms` | `-20` fewer calls |
| `cdp.emulate_device` | 95 / `8,247.0ms` / `64.47ms` | 95 / `11,493.5ms` / `76.46ms` | noisy under BG load |
| `step.verify` | 544 / `225,790.0ms` / `220.92ms` | 544 / `198,067.0ms` / `200.25ms` | `-12.3%` tot |
| `step.mutate` | 398 / `99,135.4ms` / `163.70ms` | 398 / `86,555.9ms` / `131.16ms` | `-12.7%` tot |

Raw traces and SVG timelines are stored in gitignored `perf/artifacts/2026-12-30-integrated-main/`.
