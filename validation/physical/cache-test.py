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
    ext_ram = ext_artifact / "ram.bin"
    ext_disk.write_bytes(b"overlay")
    ext_vmstate.write_bytes(b"x" * 4096)
    ext_ram.write_bytes(b"r" * 8192)
    (ext_artifact / "metadata.json").write_text(json.dumps({
        "key": ext_key, "name": "External", "format": SNAPSHOT_FORMAT,
    }))
    ext_config = {"cache": temporary, "max_cache_gib": 1}
    with patch("qemu.vm_state_bytes", side_effect=AssertionError("External snapshots must read vmstate.bin/ram.bin sizes directly")):
        ext_item, = manage(ext_config, "list", "")
    expected_bytes = (
        ext_disk.stat().st_blocks * 512
        + ext_vmstate.stat().st_blocks * 512
        + ext_ram.stat().st_blocks * 512
    )
    assert ext_item["allocated_bytes"] == expected_bytes and ext_item["accounted_bytes"] == expected_bytes
    assert ext_item["vm_state_bytes"] == 4096 + 8192

    ver_worker = Worker.__new__(Worker)
    ver_worker.run_id = temporary
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    ver_worker.mark_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    assert ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "cafebabe", ext_ram, "feedface")
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "bad00000")
    ext_ram.write_bytes(b"s" * 16384)
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    ver_worker.mark_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    ext_vmstate.write_bytes(b"y" * 8192)
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface")
    ver_worker.mark_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface", ext_disk, "diskhash1")
    assert ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface", ext_disk, "diskhash1")
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface", ext_disk, "diskhash2")
    ext_disk.write_bytes(b"d" * 8192)
    assert not ver_worker.is_verified(ext_key, ext_vmstate, "deadbeef", ext_ram, "feedface", ext_disk, "diskhash1")

# Verify shared ancestor locking, sibling parallelism, build coalescing, and invalidation upgrade.
import threading

def make_worker(cache_dir, run_dir):
    w = Worker.__new__(Worker)
    w.cache = Path(cache_dir)
    w.run_id = str(run_dir)
    w.config = {"cache": str(cache_dir), "timeout_seconds": 5, "max_cache_gib": 1}
    w.locks = {}
    w.lock_modes = {}
    w.entries = {}
    w.guest = None
    w.booted_key = None
    w.active_lock = None
    return w

def write_snapshot(cache_dir, key, name):
    artifact = Path(cache_dir) / key
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "disk.qcow2").write_bytes(b"disk")
    (artifact / "vmstate.bin").write_bytes(b"vmstate")
    (artifact / "ram.bin").write_bytes(b"ram")
    (artifact / "metadata.json").write_text(json.dumps({
        "key": key, "name": name, "format": SNAPSHOT_FORMAT,
    }))

with tempfile.TemporaryDirectory() as temporary:
    cache = Path(temporary) / "cache"
    cache.mkdir(mode=0o700)
    run_dir = Path(temporary) / "run"
    run_dir.mkdir()
    root_key = "1" * 64
    child_a_key = "2" * 64
    child_b_key = "3" * 64
    write_snapshot(cache, root_key, "Root")

    w1 = make_worker(cache, run_dir)
    w2 = make_worker(cache, run_dir)
    try:
        root_entry = {"key": root_key, "name": "Root"}
        child_a = {"key": child_a_key, "name": "Child A"}
        child_b = {"key": child_b_key, "name": "Child B"}

        # 1. Both workers hold LOCK_SH(root) concurrently and lock sibling missing children independently.
        assert w1.lookup([root_entry, child_a]) == {"hits": [root_key], "failure": None}
        assert w2.lookup([root_entry, child_b]) == {"hits": [root_key], "failure": None}
        assert w1.lock_modes == {root_key: "sh"}
        assert w2.lock_modes == {root_key: "sh"}
        assert w1.lock_build(child_a) == {"status": "build"}
        assert w2.lock_build(child_b) == {"status": "build"}
        assert w1.lock_modes == {root_key: "sh", child_a_key: "ex"}
        assert w2.lock_modes == {root_key: "sh", child_b_key: "ex"}

        # 2. While root is held with LOCK_SH, cache clear leaves root intact in active.
        cleared = manage({"cache": str(cache), "max_cache_gib": 1}, "clear", "")
        assert cleared["active"] == [root_key] and (cache / root_key).is_dir()

        # 3a. Publishing childA and downgrading to LOCK_SH wakes a waiting lookup() with childA as a hit.
        w2.unlock()
        result = {}
        waiter = threading.Thread(target=lambda: result.setdefault("lookup", w2.lookup([root_entry, child_a])))
        waiter.start()
        time.sleep(0.1)
        assert waiter.is_alive()
        write_snapshot(cache, child_a_key, "Child A")
        w1.acquire_lock(child_a_key, "Child A", exclusive=False)
        waiter.join(timeout=3)
        assert not waiter.is_alive()
        assert result["lookup"] == {"hits": [root_key, child_a_key], "failure": None}
        assert w2.lock_modes == {root_key: "sh", child_a_key: "sh"}

        # 3b. When w2 enters lock_build() while w1 holds LOCK_EX, downgrading wakes w2 with status="hit".
        w1.unlock()
        w2.unlock()
        assert w1.lock_build({**child_a, "invalidated": True}) == {"status": "build"}
        build_result = {}
        waiter = threading.Thread(target=lambda: build_result.setdefault("lock", w2.lock_build(child_a)))
        waiter.start()
        time.sleep(0.1)
        assert waiter.is_alive()
        w1.acquire_lock(child_a_key, "Child A", exclusive=False)
        waiter.join(timeout=3)
        assert not waiter.is_alive()
        assert build_result["lock"] == {"status": "hit"}
        assert w2.lock_modes[child_a_key] == "sh"

        # 4. lock_build(invalidated=True) safely releases LOCK_SH and acquires LOCK_EX to rebuild.
        w1.unlock()
        assert w2.lock_build({**child_a, "invalidated": True}) == {"status": "build"}
        assert w2.lock_modes == {child_a_key: "ex"}
    finally:
        w1.unlock()
        w2.unlock()

# Verify zstd exec migration transport and file fallback for Machine.save_state / load_state.
import qemu as qemu_module

class StubMachine(qemu_module.Machine):
    def __init__(self, use_shared_ram=False):
        self.use_shared_ram = use_shared_ram
        self.calls = []
        self.on_migrate = None

    def qmp(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == "migrate" and self.on_migrate is not None:
            self.on_migrate()
        return {}

    def wait_migration(self, action):
        self.calls.append(("wait_migration", {"action": action}))
        return {"status": "completed"}

with tempfile.TemporaryDirectory() as temporary:
    target = Path(temporary) / "vmstate.bin"

    with patch.object(qemu_module, "USE_ZSTD_VMSTATE", True), patch.object(qemu_module, "ZSTD_BIN", "/usr/bin/zstd"):
        machine = StubMachine(use_shared_ram=False)
        machine.on_migrate = lambda: target.write_bytes(b"compressed")
        machine.save_state(target)
        migrate_args = dict(machine.calls)["migrate"]
        channel = migrate_args["channels"][0]["addr"]
        assert channel["transport"] == "exec", channel
        assert channel["args"] == [
            "/bin/sh",
            "-c",
            '"$1" -1 -T1 -q -f -o "$2.tmp" && mv -f "$2.tmp" "$2"',
            "_",
            "/usr/bin/zstd",
            str(target),
        ], channel

        machine.calls.clear()
        machine.load_state(target)
        incoming = dict(machine.calls)["migrate-incoming"]["channels"][0]["addr"]
        assert incoming == {"transport": "exec", "args": ["/usr/bin/zstd", "-d", "-q", "-c", str(target)]}, incoming

    with patch.object(qemu_module, "USE_ZSTD_VMSTATE", False):
        machine = StubMachine(use_shared_ram=False)
        machine.save_state(target)
        channel = dict(machine.calls)["migrate"]["channels"][0]["addr"]
        assert channel == {"transport": "file", "filename": str(target), "offset": 0}, channel

        machine.calls.clear()
        machine.load_state(target)
        incoming = dict(machine.calls)["migrate-incoming"]["channels"][0]["addr"]
        assert incoming == {"transport": "file", "filename": str(target), "offset": 0}, incoming

# Verify Worker.stop(release_slot=True) resets mock_server state before reuse.
class StubMockServer:
    def __init__(self):
        self.calls = []

    def set_scope(self, payload):
        self.calls.append(payload)

reset_worker = Worker.__new__(Worker)
reset_worker.guest = None
reset_worker.active_lock = None
reset_worker.slot = None
reset_worker.mock_server = StubMockServer()
reset_worker.stop(release_slot=False)
assert reset_worker.mock_server.calls == [], reset_worker.mock_server.calls
reset_worker.stop(release_slot=True)
assert reset_worker.mock_server.calls == [{}], reset_worker.mock_server.calls

# Verify clone_file() CoW isolation (in-process clonefile on Darwin + fallback path).
import platform as _platform
from qemu import clone_file, ensure_overlay_template

with tempfile.TemporaryDirectory() as temporary:
    src = Path(temporary) / "src.bin"
    src.write_bytes(b"pinball-cow-test")
    dst = Path(temporary) / "dst.bin"
    clone_file(src, dst)
    assert dst.read_bytes() == b"pinball-cow-test"
    assert src.stat().st_ino != dst.stat().st_ino
    dst.write_bytes(b"modified-clone!!")
    assert src.read_bytes() == b"pinball-cow-test"

    if _platform.system() == "Darwin":
        dst2 = Path(temporary) / "dst2.bin"
        with patch.object(qemu_module, "_DARWIN_CLONEFILE", None):
            clone_file(src, dst2)
        assert dst2.read_bytes() == b"pinball-cow-test"
        assert src.stat().st_ino != dst2.stat().st_ino

# Verify ensure_overlay_template() skips cleanly when lock is held and creates once when free.
with tempfile.TemporaryDirectory() as temporary:
    cache = Path(temporary)
    t_key = "d" * 64
    t_dir = cache / t_key
    t_dir.mkdir()
    t_backing = t_dir / "disk.qcow2"
    t_backing.write_bytes(b"backing")
    import fcntl as _fcntl
    lock_file = cache / f"{t_key}.overlay.lock"
    with lock_file.open("a") as held:
        _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        with patch("qemu.create_overlay", side_effect=AssertionError("Must skip when lock is held")):
            assert ensure_overlay_template(cache, t_key, t_backing) is None

    def fake_create(backing, target):
        assert backing == t_backing
        Path(target).write_bytes(b"tmpl")

    with patch("qemu.create_overlay", side_effect=fake_create) as mock_create:
        created = ensure_overlay_template(cache, t_key, t_backing)
        assert created == t_dir / "overlay-template.qcow2" and created.read_bytes() == b"tmpl"
        assert mock_create.call_count == 1
        assert ensure_overlay_template(cache, t_key, t_backing) == created
        assert mock_create.call_count == 1

# Verify Machine.__init__ sets cache.no-flush=on only for ephemeral_disk=True.
from contextlib import ExitStack as _ExitStack

class FakeProc:
    def poll(self):
        return None
    def terminate(self):
        pass
    def kill(self):
        pass
    def wait(self, timeout=None):
        return 0

class FakeControl:
    def __init__(self, lines):
        self._lines = list(lines)
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        pass
    def write(self, _data):
        pass
    def flush(self):
        pass
    def readline(self):
        return self._lines.pop(0) if self._lines else b""

class FakeSocket:
    def __init__(self, *_args, **_kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        pass
    def connect(self, _addr):
        pass
    def settimeout(self, _timeout):
        pass
    def makefile(self, _mode):
        return FakeControl([b'{"QMP": {}}\n', b'{"return": {}}\n'])

def capture_blockdev(ephemeral_disk):
    captured = []
    def fake_popen(cmd, **_kwargs):
        captured.append(cmd)
        return FakeProc()
    cfg = {
        "cdp_port": 9223,
        "app_port": 8080,
        "memory_mib": 2048,
        "cpus": 2,
        "kernel": "/k",
        "initrd": "/i",
        "kernel_args": "console=ttyAMA0",
    }
    with tempfile.TemporaryDirectory() as tmp:
        with _ExitStack() as stack, \
             patch("qemu.free_port", side_effect=[40001, 40002]), \
             patch("qemu.subprocess.Popen", side_effect=fake_popen), \
             patch("qemu.socket.socket", side_effect=FakeSocket):
            qemu_module.Machine(
                stack, cfg, Path(tmp) / "disk.qcow2", tmp,
                incoming=True, ephemeral_disk=ephemeral_disk,
            )
    cmd = captured[0]
    return cmd[cmd.index("-blockdev") + 1]

assert "cache.no-flush=on" in capture_blockdev(True)
assert "cache.no-flush=on" not in capture_blockdev(False)

# Verify Worker.save() refuses ephemeral_disk=True even when USE_MMAP_RAM is False (Linux path).
guard_worker = Worker.__new__(Worker)
guard_worker.lock_modes = {ext_key: "ex"}
guard_worker.guest = object()
guard_worker.writable_ram = True
guard_worker.ram_path = Path("/unused")
guard_worker.ephemeral_disk = True
with patch.object(qemu_module, "USE_MMAP_RAM", False):
    try:
        guard_worker.save(ext_key)
    except ValueError as error:
        assert "durable disk" in str(error), error
    else:
        raise AssertionError("Worker.save() accepted an ephemeral_disk=True guest")
# Verify cache integrity hardening: same-size preserved-mtime edits, corruption recovery,
# concurrent fingerprint cache merges, strict integrity mode, overlay-template sidecar,
# and trace redaction / URL sanitization.
from qemu import (
    FINGERPRINT_CACHE_VERSION,
    Tracer,
    _overlay_template_valid,
    _prepare_overlay_template,
    cached_digest,
    digest,
    file_fingerprint,
    load_fingerprint_cache,
    save_fingerprint_cache,
)

with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    cache = root / "cache"
    cache.mkdir(mode=0o700)
    target = root / "input.bin"
    target.write_bytes(b"aaaa")
    orig_stat = target.stat()
    fp_cache_file, fp_cache = load_fingerprint_cache({"cache": str(cache)})
    assert fp_cache_file == cache / ".fingerprint-cache.json"
    fp_dirty = {}
    d1 = cached_digest(target, fp_cache, fp_dirty)
    assert d1 == digest(target)
    save_fingerprint_cache(fp_cache_file, fp_cache, fp_dirty)
    assert (fp_cache_file.stat().st_mode & 0o777) == 0o600
    assert json.loads(fp_cache_file.read_text())["version"] == FINGERPRINT_CACHE_VERSION

    # Same-size modification with preserved mtime_ns MUST invalidate cached_digest via st_ctime_ns.
    target.write_bytes(b"bbbb")
    os.utime(target, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    _, reloaded = load_fingerprint_cache({"cache": str(cache)})
    d2 = cached_digest(target, reloaded)
    assert d2 != d1 and d2 == digest(target)

    # Corrupt .fingerprint-cache.json recovers cleanly.
    fp_cache_file.write_text("{not valid json")
    _, recovered = load_fingerprint_cache({"cache": str(cache)})
    assert recovered == {}

    # Legacy unversioned .fingerprint-cache.json without dev/ctime_ns is discarded.
    fp_cache_file.write_text(json.dumps({str(target): {"ino": orig_stat.st_ino, "mtime_ns": orig_stat.st_mtime_ns, "size": 4, "sha256": d1}}))
    _, legacy = load_fingerprint_cache({"cache": str(cache)})
    assert legacy == {}

    # Exact-type validation rejects bool masquerading as int.
    target.write_bytes(b"x")
    bool_map = {str(target): {**file_fingerprint(target), "size": True, "sha256": d2}}
    assert cached_digest(target, bool_map) == digest(target)

    # Concurrent save_fingerprint_cache merges dirty entries without clobbering.
    f_a = root / "a.txt"
    f_b = root / "b.txt"
    f_a.write_bytes(b"alpha")
    f_b.write_bytes(b"beta")
    _, m_a = load_fingerprint_cache({"cache": str(cache)})
    _, m_b = load_fingerprint_cache({"cache": str(cache)})
    dirty_a, dirty_b = {}, {}
    cached_digest(f_a, m_a, dirty_a)
    cached_digest(f_b, m_b, dirty_b)
    save_fingerprint_cache(fp_cache_file, m_a, dirty_a)
    save_fingerprint_cache(fp_cache_file, m_b, dirty_b)
    _, merged = load_fingerprint_cache({"cache": str(cache)})
    assert str(f_a) in merged and str(f_b) in merged

    # Strict integrity mode bypasses both cached_digest and is_verified.
    with patch.dict(os.environ, {"PINBALL_STRICT_INTEGRITY": "1"}):
        with patch("qemu.digest", side_effect=AssertionError("strict mode must recompute digest")):
            try:
                cached_digest(f_a, merged)
            except AssertionError:
                pass
            else:
                raise AssertionError("strict mode reused cached fingerprint digest")

    # Same-size preserved-mtime edit invalidates .verified/{key}.json and corrupt marker recovers.
    v_worker = Worker.__new__(Worker)
    v_worker.cache = cache
    v_worker.run_id = temporary
    v_key = "e" * 64
    v_vm = root / "vmstate.bin"
    v_vm.write_bytes(b"1111")
    v_stat = v_vm.stat()
    v_worker.mark_verified(v_key, v_vm, d1)
    assert v_worker.is_verified(v_key, v_vm, d1)
    assert (v_worker.verification_path(v_key).stat().st_mode & 0o777) == 0o600
    with patch.dict(os.environ, {"PINBALL_STRICT_INTEGRITY": "1"}):
        assert not v_worker.is_verified(v_key, v_vm, d1)
    v_vm.write_bytes(b"2222")
    os.utime(v_vm, ns=(v_stat.st_atime_ns, v_stat.st_mtime_ns))
    assert not v_worker.is_verified(v_key, v_vm, d1)
    v_worker.verification_path(v_key).write_text("{corrupt")
    assert not v_worker.is_verified(v_key, v_vm, d1)

    # overlay-template.json sidecar detects stale/corrupt/moved template and cleans up temp on error.
    backing = root / "backing.qcow2"
    backing.write_bytes(b"backing-data")
    tmpl = root / "overlay-template.qcow2"
    sidecar = root / "overlay-template.json"
    with patch("qemu.create_overlay", side_effect=lambda b, t: Path(t).write_bytes(b"tmpl-data")):
        assert _prepare_overlay_template(tmpl, sidecar, backing)
    assert _overlay_template_valid(tmpl, sidecar, backing)
    assert not _overlay_template_valid(tmpl, sidecar, root / "moved-backing.qcow2")
    tmpl_stat = tmpl.stat()
    tmpl.write_bytes(b"XXXX-data")
    os.utime(tmpl, ns=(tmpl_stat.st_atime_ns, tmpl_stat.st_mtime_ns))
    assert not _overlay_template_valid(tmpl, sidecar, backing)
    def fail_overlay(b, t):
        Path(t).write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, "qemu-img")
    import subprocess
    with patch("qemu.create_overlay", side_effect=fail_overlay):
        assert not _prepare_overlay_template(tmpl, sidecar, backing)
    assert not list(root.glob("overlay-template.qcow2.*.tmp"))

    # Tracer redacts secrets (longest-first), strips URL credentials/queries/fragments, and sets 0600.
    trace_dir = root / "trace"
    tracer = Tracer(trace_dir=str(trace_dir), secrets=["tok", "tok-secret-99", "Private Branch"])
    with tracer.span(
        "qemu.lock_build",
        branch="Private Branch",
        note="Bearer tok-secret-99 and tok\x07",
        url="https://user:pw@example.com:8443/api?token=abc#frag",
        path="/health?secret=1#x",
    ):
        pass
    tracer.close()
    trace_file = next(trace_dir.glob("qemu-*.jsonl"))
    assert (trace_file.stat().st_mode & 0o777) == 0o600
    event = json.loads(trace_file.read_text().strip())
    assert event["args"]["branch"] == "[REDACTED]", event
    assert event["args"]["note"] == "Bearer [REDACTED] and [REDACTED]", event
    assert event["args"]["url"] == "https://example.com:8443/api", event
    assert event["args"]["path"] == "/health", event
