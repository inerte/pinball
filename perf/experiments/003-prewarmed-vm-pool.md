# Experiment 003: Prewarmed Environment Pool

- **Status:** Evaluated — **not adopted** for 10-core M4; conditional win on 32+ core hosts
- **Script:** [perf/scripts/prewarm_experiment.py](../scripts/prewarm_experiment.py)
- **Raw data:** [prewarm_experiment.json](../runs/2026-12-29-macos-m4-24gb-emilia/prewarm_experiment.json)

## Hypothesis

Restoring upcoming snapshots into a bounded pool while current tests execute should hide VM restore latency from the critical path while preserving 1-use-per-VM immutability.

## Measurement (24 real Emilia snapshot restores + CDP connect + 1 assertion + destroy)

| Config | Wall (s) | Tests/s | Wait Med (ms) | Wait p95 (ms) | QEMU Max | RSS Max | CPU Med % | Swap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `ondemand_w6_sync` (cold cache) | 5.65 | 4.25 | 119.5 | 134.1 | 6 | 3065 MiB | 255% | 0.0 |
| `prewarm_p2_w6_async` | 2.97 | 8.08 | **0.0** | 282.9 | 9 | 4537 MiB | 401% | 0.0 |
| `prewarm_p4_w6_async` | 2.88 | 8.33 | **0.0** | 206.0 | 13 | 4870 MiB | 471% | 0.0 |
| **`ondemand_w8_sync` (hot cache)** | **2.34** | **10.26** | 135.6 | 176.1 | 8 | 3554 MiB | 530% | 0.0 |
| `prewarm_p4_w8_async` | 2.88 | 8.33 | **0.0** | 243.6 | 15 | 5528 MiB | 672% | 0.0 |

## Verdict

After Batch 1 dropped restore to `~112–128ms`, **on-demand `w=8` outperformed prewarming** on a 10-core M4 (`2.34s` vs `2.88s`) with **2 GiB less RSS** and **142% less CPU**. Prewarmed idle VMs compete for scarce CPU cores. Revisit only on 32+ core hosts (e.g., M5 Max/Ultra, AWS KVM) or when tests spend long periods idle on timers/network.
