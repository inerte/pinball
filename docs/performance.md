# Pinball benchmark

> **Cross-machine performance archive:** For real-world end-to-end benchmarks across machines (macOS HVF, Linux KVM CI, AWS, etc.), machine profiles, experiments (wins and dead ends), the living roadmap, and runnable harness scripts, see [perf/README.md](../perf/README.md).

Host macOS-27.2.1-arm64-arm-64bit, arm64, 10 logical CPUs.
v26.15.0.
12.29.0.
Version 1.65.1.
Each cell reports median / p95 from 7 samples in milliseconds.

| Scenarios | Parse ms | Resolve ms | Full compile ms | TypeScript bytes |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 0.044 / 0.171 | 0.144 / 0.295 | 11.913 / 14.656 | 5853 |
| 100 | 0.090 / 0.180 | 1.068 / 1.531 | 31.479 / 41.850 | 58901 |
| 1000 | 1.156 / 1.696 | 7.355 / 14.653 | 172.516 / 188.838 | 592987 |

Warm CLI through Playwright test listing: 316.343 / 371.074 ms.

| Backend scenario | End-to-end ms | Playwright test duration ms |
| --- | ---: | ---: |
| Generated | 602.629 / 767.725 | 4.000 / 7.000 |
| Handwritten | 596.878 / 765.698 | 4.000 / 10.000 |

Reproduce with `cargo build --release --locked` and `python3 validation/benchmark.py`.
Parse timing covers behavioral source. Vocabulary loading and validation are included in full compile time. The fixture is intentionally small, so process startup dominates. Generated code size excludes IR and configuration.

## Persistent branching

Measured on the Apple Silicon development Mac with QEMU 11.2 HVF and an
Alpine 3.23 Linux ARM64 guest. The five-scenario run used up to two guests
with 2 GiB RAM and two vCPUs each. Wall time includes the CLI, integrity
checks, VM processes, CDP reconnection, and Playwright Test.

| Experiment | Result |
| --- | ---: |
| Minimal Linux guest boot to serial readiness | 0.372 s |
| Minimal Linux guest snapshot creation | 0.250 s |
| Two minimal guest restores to first successful serial read | 0.353 s |
| Browser guest boot to authenticated Chromium interaction | 1.807 s |
| Browser guest snapshot creation | 1.782 s |
| Five-scenario cold cache with four branches created | 42.778 s |
| Five-scenario warm cache median from three runs | 14.471 s |
| Five-scenario warm cache maximum from three runs | 14.962 s |
| After editing a leaf scenario | 14.346 s |
| After invalidating the memory branch | 20.420 s |
| After corrupting the memory branch artifact | 21.778 s |

Every warm run restored five isolated environments and executed all five
scenarios. The leaf edit reused all four snapshot keys. Invalidation and
corruption each rebuilt one branch. The cache reported about 10 GiB of
allocated blocks across four QCOW2 files. APFS can share extents across
these files, so their sum is a conservative accounting figure. Three
samples support a median and observed maximum. They provide limited
evidence about tail latency.

Reproduce with `python3 validation/physical/probe.py`,
`python3 validation/physical/browser-probe.py`, and
`python3 validation/physical/framework.py`. The regression suite now also
includes cancellation and an optional guest SQLite and filesystem bridge.

The expanded six-scenario run with guest SQLite and filesystem checks
took 36.674 s cold, 22.988 s warm, and 36.219 s with persistent caching
disabled. Editing a leaf preserved all snapshots. Invalidating or
corrupting one artifact each rebuilt only that branch. Two separate CLI
processes built three shared prerequisites once between them.

A later browser probe measured 1.080 s to the first authenticated browser
interaction, 0.880 s to capture the original snapshot, 3.190 s to restore
two clones and interact with both, and 5.762 s to capture a modified child
snapshot. The concurrent QEMU processes reported 1,025,424 KiB of combined
sampled resident memory. This single resident-memory sample includes only QEMU processes and can count shared host pages more than once.

After adding cache cleanup leases, a separate six-scenario smoke run took
36.902 s cold and 16.981 s warm. Editing one leaf took 16.900 s and
reused every prerequisite.
