# Run Report: Concurrent Snapshot Restoration 4-Way Interleaved Benchmark

- **Run ID:** `2026-12-30-macos-m4-24gb-emilia-concurrent-restore`
- **Machine:** Mac mini M4 (`Apple M4`, 10 cores: 4P+6E, 24 GiB unified RAM, APFS, macOS 27.2.1 `26B131`, QEMU 11.2.0 HVF)
- **Pinball:** `main` `8d72efd` vs `perf/concurrent-restore`
- **Emilia:** `2082afa4822b31f5412d5e90aca24fee090f6899` (zero production edits), 56 scenarios / 95 executions (56 Desktop Chrome + 39 iPhone 15)
- **Host window:** Exclusive (`0` external `qemu-system-aarch64` processes before/after, `59% -> 49%` free RAM, swap `2449.19 -> 1544.44 MiB`, `0.0 MiB` delta on all `conc_signin` runs)
- **Pass rate:** `2,470 / 2,470` executions (`26/26` runs passed, `0` failures, `0` flakes)
- **Experiment doc:** [020-concurrent-snapshot-restore-and-readiness.md](../../experiments/020-concurrent-snapshot-restore-and-readiness.md)

## Headline Results (`w = 8`, `n = 5` interleaved warm rounds)

| Variant | Warm Min | Warm Med | Warm Mean | Warm P95 | Warm Max | Tests/s | Traced `snapshot.restore` p50/p95/p99 | Traced Retries |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `main_signin` | 35.05s | 35.66s | 37.80s | 44.45s | 46.44s | 2.66/s | `871.9 / 6298.8 / 8489.4ms` | `38` (`22` restores) |
| **`conc_signin`** | **32.46s** | **32.89s** | **32.91s** | **33.28s** | **33.33s** | **2.89/s** | **`402.8 / 1697.4 / 2694.0ms`** | **`0`** |
| `main_auth_session` | 35.10s | 35.45s | 36.98s | 41.91s | 43.52s | 2.68/s | `517.1 / 2015.7 / 3005.0ms` | `5` (`5` restores) |
| `conc_auth_session` | 32.49s | 35.01s | 34.60s | 36.91s | 37.19s | 2.71/s | `406.2 / 1857.6 / 3313.8ms` | **`0`** |

- `conc_signin` won **5/5** paired warm rounds vs `main_signin` (`-2.77s, -13.10s, -2.24s, -2.59s, -3.73s`; median **`-2.77s` / `-7.8%`**).
- Warm `w = 3` (`created = 0`): `main_signin` `68.94s` vs `conc_signin` **`57.75s`** (`-11.19s` / `-16.2%`).
- `conc_auth_session` beat `main_auth_session` (`-0.44s` med, `-5.00s` p95, `0` vs `5` retries) but trailed `conc_signin` (`35.01s` vs `32.89s` med) because cookie-dependent `restore_path` must wait for `cdp.connect` before issuing the request.
- Raw matrix data: [matrix-restore4.json](matrix-restore4.json).
- Trace summaries:
  - [main_signin](trace-restore4-main_signin-w8-summary.json)
  - [conc_signin](trace-restore4-conc_signin-w8-summary.json)
  - [main_auth_session](trace-restore4-main_auth_session-w8-summary.json)
  - [conc_auth_session](trace-restore4-conc_auth_session-w8-summary.json)
