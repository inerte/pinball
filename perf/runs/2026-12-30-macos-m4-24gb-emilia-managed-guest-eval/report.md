# Run Report: Managed Guest Evaluation of Draft PRs #25 & #26

- **Run ID:** `2026-12-30-macos-m4-24gb-emilia-managed-guest-eval`
- **Machine:** Mac mini M4 (`Apple M4`, 10c 4P+6E, 24 GiB unified RAM, APFS, macOS 27.2.1 `26B131`, QEMU 11.2.0 HVF)
- **Pinball:** `main` `7bed027` (post-PR #30) vs rebuilt guest images for PR #26 (B) and PR #25 split into `/dev/shm` only (C) and safe background-service suppression flags only (D)
- **Emilia:** `2659dc68` (zero production edits), 56 scenarios / 95 executions (56 Desktop Chrome + 39 iPhone 15)
- **Experiment doc:** [021-managed-guest-pr25-pr26-evaluation.md](../../experiments/021-managed-guest-pr25-pr26-evaluation.md)

## Summary

| Pair | Variant | Cold `w = 3` | Warm Med (`w = 8`, `n = 5`) | Warm Mean | Paired Wins vs A | `disk.qcow2` (18 snaps) | Disposition |
|---|---|---:|---:|---:|---:|---:|---|
| 1 (AB) | A (`main` `7bed027`) | **103.12s** | **35.29s** | 35.41s | — | 818.62 MiB | Keep |
| 1 (AB) | B (PR #26 `cdp-relay.py`) | 104.14s | 36.40s (`+3.1%`) | 36.87s | 1/5 | 775.19 MiB | **Closed** |
| 2 (AC) | A (`main` `7bed027`) | — | 33.80s | 34.09s | — | 818.62 MiB | Keep |
| 2 (AC) | C (PR #25 `/dev/shm` only) | 109.12s | 33.35s (`-1.3%`) | 33.34s (`-2.2%`) | 3/5 | 781.81 MiB | **Closed (mixed/inconclusive)** |
| 3 (AD, clean) | A (`main` `7bed027`) | — | **36.35s** | 37.51s | — | 818.62 MiB | Keep |
| 3 (AD, clean) | D (PR #25 9 safe flags) | 109.49s | 37.08s (`+2.0%`) | 38.68s (`+3.1%`) | 0/5 | 763.88 MiB | **Closed** |

All pairs and compact trace summaries are stored in this directory:
- `matrix-guest-{ab,ac,ad,ad-clean}.json`
- `trace-guest-*-w8-summary.json`
- `snapshot-sizes-{ab,ac,ad}.json`
