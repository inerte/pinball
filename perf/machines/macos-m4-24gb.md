# Machine Profile: `macos-m4-24gb`

| Field | Value |
|---|---|
| Hardware | Mac mini M4 (`Apple M4`, 10 cores: 4P + 6E) |
| Memory | 24 GiB unified RAM |
| Storage | Internal NVMe SSD, APFS |
| OS | macOS 27.2.1 (`26B131`), `arm64` |
| Hypervisor | QEMU `11.2.0` (`-accel hvf -cpu host -machine virt-11.2,gic-version=3`) |
| Snapshot format | `mmap-v2` (`memory-backend-file` + `x-ignore-shared`, APFS `cp -c` CoW) |

## Recommended Configuration (Emilia Guest: Chromium + Wrangler/workerd)

```toml
[environment.qemu]
memory_mib = 2048
max_concurrent = 8
max_cache_gib = 40
```

- **Optimal concurrency:** `w=8` (`37.79s` warm median, `±0.20s` variance, `5.28 GiB` peak QEMU RSS, `0.0 MiB` swap). `w=6` is close (`40.45s`) with slightly lower tail latency. `w=10` plateaus/regresses slightly (`47.45s` on Batch 1).
- **Physical memory per guest:** `228 MB` before browser interaction, `234 MB` after (`footprint <pid>`). `ps` RSS reports ~`510 MiB` because it double-counts shared `ram.bin` pages.
- **APFS disk accounting note:** 18 snapshots show `39.28 GiB` conservative `allocated_bytes` (each `ram.bin` appears 2.0 GiB), while actual physical APFS delta is ~6–7 GiB due to CoW extent sharing.

## Recorded Runs

- [2026-12-29-macos-m4-24gb-emilia](../runs/2026-12-29-macos-m4-24gb-emilia/report.md)
