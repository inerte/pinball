# Pinball benchmark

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
