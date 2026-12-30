# Machine Profile: `gha-ubuntu-latest-kvm`

| Field | Value |
|---|---|
| Hardware | GitHub Actions `ubuntu-latest` (standard free runner) |
| CPU / RAM | 4 vCPU, ~16 GiB RAM (`/dev/shm` ~3.9 GiB) |
| Storage | ext4 on runner SSD (~14 GiB free on `/dev/root` without cleanup) |
| Hypervisor | QEMU KVM (`-machine q35 -accel kvm -cpu host -vga none`) |
| Snapshot format | `zstd-v1` (anonymous guest RAM compressed with `zstd -1 -T1`) |

## Known Behavior & Quirks

- **Why `zstd-v1` instead of `mmap-v2`:** On ext4, `share=on` mmap-backed guest RAM stalls boot ~6× (`40.4s` vs `6.8s`) under dirty-page writeback, and `/dev/shm` (`3.9 GiB`) is too small for concurrent 2 GiB branch builds. See [001-snapshot-storage-apfs-vs-linux.md](../experiments/001-snapshot-storage-apfs-vs-linux.md).
- **Pre-Batch-2 CI baseline (Emilia 4 shards/device):** Warm prepare `~42s`, runner prep `10–20s`, shard tests `1m03s–2m18s`, total warm CI `~4m00s`.
- **Not yet measured with Batch 1/2:** Run the workflow on `perf/investigation` and record the first `perf/runs/YYYY-MM-DD-gha-ubuntu-latest-kvm-emilia/` summary.
- **Note on APFS template overlay:** `overlay-template.qcow2` cloning is gated to macOS (`platform.system() == "Darwin"`); all other Batch 1/2 wins (`mock_server.py`, persistent `.verified`, persistent Python worker, QMP `MIGRATION` events, cached `fingerprint()`, skipping `ready_path` SSR on browser restores) apply directly on Linux KVM.
