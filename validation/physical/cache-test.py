"""Check that pruning leaves a leased directory alone."""
import os
import shutil
from pathlib import Path
import tempfile
import time
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runtime"))
from qemu import leased_directory, prune_abandoned

with tempfile.TemporaryDirectory() as temporary:
    cache = Path(temporary)
    abandoned = cache / "staging-abandoned"
    abandoned.mkdir()
    old = time.time() - 7200
    os.utime(abandoned, (old, old))
    with leased_directory(cache, "guest-") as active:
        os.utime(active, (old, old))
        if shutil.which("lsof"):
            assert prune_abandoned(cache) == [abandoned.name]
            assert not abandoned.exists()
        assert active.is_dir()

import json
from unittest.mock import patch
from qemu import Worker, manage

with tempfile.TemporaryDirectory() as temporary:
    cache = Path(temporary)
    key = "a" * 64
    artifact = cache / key
    artifact.mkdir()
    image = artifact / "disk.qcow2"
    image.write_bytes(b"older image")
    manifest = artifact / "metadata.json"
    original = json.dumps({"key": key, "name": "Older", "allocated_bytes": 0})
    manifest.write_text(original)
    config = {"cache": temporary, "max_cache_gib": 1}
    try:
        manage(config, "unknown-operation", "")
    except ValueError:
        assert image.exists()
    else:
        raise AssertionError("Unknown operation was accepted")
    with patch("qemu.vm_state_bytes", return_value=123) as inspect_image:
        item, = manage(config, "list", "")
        assert item["vm_state_bytes"] == 123 and item["accounted_bytes"] == image.stat().st_blocks * 512
        assert item["allocated_bytes"] == item["accounted_bytes"]
        assert inspect_image.call_args.args == (image,)
    assert manifest.read_text() == original
    with patch("qemu.vm_state_bytes", return_value=None):
        assert manage(config, "inspect", "Older")[0]["vm_state_bytes"] is None
    with patch("qemu.vm_state_bytes", side_effect=AssertionError("Stats must not inspect VM state")):
        stats = manage(config, "stats", "")
    assert stats["accounted_bytes"] == item["accounted_bytes"]
    assert stats["quota_bytes"] == 1024**3
    assert stats["remaining_quota_bytes"] == 1024**3 - item["accounted_bytes"]
    assert stats["filesystem_free_bytes"] > 0 and "Conservative on APFS" in stats["accounting"]

    worker = Worker.__new__(Worker)
    worker.cache, worker.config = cache, config
    worker.entries = {
        "b" * 64: {"key": "b" * 64, "name": "Child", "parent": key,
                   "fingerprints": {"environment": "current", "project": "chromium-light"}},
    }
    entry = json.loads(original)
    entry["fingerprints"] = {"environment": "current", "project": "chromium-light"}
    manifest.write_text(json.dumps(entry))
    estimate = worker.estimate("b" * 64)
    assert estimate["basis"] == "Older" and estimate["estimated_bytes"] == item["accounted_bytes"]
    assert estimate["remaining_quota_bytes"] == stats["remaining_quota_bytes"]
    worker.entries["b" * 64]["fingerprints"]["project"] = "chromium-dark"
    assert worker.estimate("b" * 64)["estimated_bytes"] is None

    try:
        worker.publish(cache / ("b" * 64), cache / "unused", {
            "key": "b" * 64, "allocated_bytes": 2 * 1024**3,
        })
    except RuntimeError as error:
        for expected in ("Candidate 2,147,483,648 bytes", f"used {item['accounted_bytes']:,} bytes",
                         "limit 1,073,741,824 bytes", "Prune at least"):
            assert expected in str(error), error
    else:
        raise AssertionError("The oversized snapshot was accepted")

import managed_guest
from qemu import host_platform

darwin_qemu = host_platform("Darwin", "arm64")
assert darwin_qemu["qemu_bin"] == "qemu-system-aarch64" and "hvf" in darwin_qemu["machine_args"]
assert host_platform("Darwin", "aarch64") == darwin_qemu
linux_qemu = host_platform("Linux", "x86_64")
assert linux_qemu["qemu_bin"] == "qemu-system-x86_64" and "kvm" in linux_qemu["machine_args"]
assert linux_qemu["blk_device"] == "virtio-blk-pci" and linux_qemu["net_device"] == "virtio-net-pci"
assert host_platform("Linux", "amd64") == linux_qemu

darwin_guest = managed_guest.host_profile("Darwin", "arm64")
assert darwin_guest["arch"] == "arm64" and darwin_guest["console"] == "ttyAMA0"
linux_guest = managed_guest.host_profile("Linux", "x86_64")
assert linux_guest["arch"] == "x86_64" and linux_guest["console"] == "ttyS0"
assert linux_guest["debian_layer"] == "95e67d9a68c49a4851abf3fb57c4ce47e2062edebb16dd0a4bd711b40f37a13b"
for fn in (host_platform, managed_guest.host_profile):
    try:
        fn("Linux", "arm64")
    except RuntimeError:
        pass
    else:
        raise AssertionError(f"{fn.__name__} accepted unsupported platform")

assert str(managed_guest.default_cache("Darwin")).endswith("Library/Caches/pinball/managed-linux")
assert str(managed_guest.default_cache("Linux")).endswith("pinball/managed-linux")

from qemu import SNAPSHOT_FORMAT

with tempfile.TemporaryDirectory() as temporary:
    cache = Path(temporary)
    ext_key = "c" * 64
    ext_artifact = cache / ext_key
    ext_artifact.mkdir()
    ext_disk = ext_artifact / "disk.qcow2"
    ext_vmstate = ext_artifact / "vmstate.bin"
    ext_disk.write_bytes(b"overlay")
    ext_vmstate.write_bytes(b"x" * 4096)
    (ext_artifact / "metadata.json").write_text(json.dumps({
        "key": ext_key, "name": "External", "format": SNAPSHOT_FORMAT,
    }))
    ext_config = {"cache": temporary, "max_cache_gib": 1}
    with patch("qemu.vm_state_bytes", side_effect=AssertionError("External snapshots must read vmstate.bin size directly")):
        ext_item, = manage(ext_config, "list", "")
    expected_bytes = ext_disk.stat().st_blocks * 512 + ext_vmstate.stat().st_blocks * 512
    assert ext_item["allocated_bytes"] == expected_bytes and ext_item["accounted_bytes"] == expected_bytes
    assert ext_item["vm_state_bytes"] == 4096

    ver_worker = Worker.__new__(Worker)
    ver_worker.run_id = temporary
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef")
    ver_worker.mark_verified(ext_key, ext_vmstate, "deadbeef")
    assert ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef")
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "cafebabe")
    ext_vmstate.write_bytes(b"y" * 8192)
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef")
