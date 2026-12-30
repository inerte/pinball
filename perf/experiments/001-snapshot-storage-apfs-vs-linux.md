# Experiment 001: Snapshot Storage — APFS `mmap-v2` vs Linux ext4 `zstd-v1`

- **Status:** Shipped in `runtime/qemu.py`
- **Question:** How should Pinball store and restore guest RAM snapshots on macOS HVF vs Linux KVM?

## Findings

| Platform | Strategy | Behavior |
|---|---|---|
| macOS APFS HVF | `mmap-v2` (`memory-backend-file` + `x-ignore-shared`, `cp -c` CoW) | O(1) cloning for branch builds, `~12–45ms` `load_state`, true on-demand `MAP_PRIVATE` paging (`228–234 MB` physical footprint per 2 GiB guest on M4). |
| Linux ext4 KVM | `mmap-v2` (`share=on` on ext4) | **Rejected:** dirty-page writeback stalls boot ~6× (`40.4s` vs `6.8s`), and `/dev/shm` (`3.9 GiB` on `ubuntu-latest`) is too small for concurrent 2 GiB branch builds. |
| Linux ext4 KVM | `zstd-v1` (`zstd -1 -T1`, anonymous RAM) | **Adopted:** ~250–400 MB/snapshot on disk, fits comfortably in `14G` free on `ubuntu-latest`, restores in `~0.76s` without ext4 writeback stalls. |

## Verdict

Keep `USE_MMAP_RAM = (platform.system() == "Darwin")` (`mmap-v2` on macOS, `zstd-v1` on Linux KVM). Re-test `mmap-v2` on Linux only on dedicated hosts with ample `tmpfs` or NVMe XFS/Btrfs reflink storage.
