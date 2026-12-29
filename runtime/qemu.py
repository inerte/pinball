"""Private worker protocol for Pinball's QEMU provider (macOS HVF and Linux KVM)."""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

# Use CoW mmap RAM snapshots (`memory-backend-file` + `x-ignore-shared`) on macOS APFS HVF,
# where `cp -c` is O(1) and saves drop ~16x (root) / ~44x (child) with half the sys CPU.
# Keep anonymous `external-v1` on Linux ext4 KVM: `share=on` backed by ext4 stalls boot
# ~6x (40.4s vs 6.8s) under dirty-page writeback, ubuntu-latest `/dev/shm` (3.9 GiB) is too
# small for concurrent 2 GiB branch builds, and anonymous `external-v1` restores in 0.76s.
USE_MMAP_RAM = platform.system() == "Darwin"
ZSTD_BIN = None if USE_MMAP_RAM else shutil.which("zstd")
USE_ZSTD_VMSTATE = ZSTD_BIN is not None
SNAPSHOT_FORMAT = "mmap-v2" if USE_MMAP_RAM else ("zstd-v1" if USE_ZSTD_VMSTATE else "external-v1")

PLATFORMS = {
    ("Darwin", "arm64"): {
        "qemu_bin": "qemu-system-aarch64",
        "machine_args": ["-machine", "virt-11.2,gic-version=3", "-accel", "hvf", "-cpu", "host"],
        "blk_device": "virtio-blk-device",
        "net_device": "virtio-net-device",
    },
    ("Linux", "x86_64"): {
        "qemu_bin": "qemu-system-x86_64",
        "machine_args": ["-machine", "q35", "-accel", "kvm", "-cpu", "host", "-vga", "none"],
        "blk_device": "virtio-blk-pci",
        "net_device": "virtio-net-pci",
    },
}


def host_platform(system=None, machine=None):
    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    if machine == "aarch64":
        machine = "arm64"
    elif machine == "amd64":
        machine = "x86_64"
    try:
        return PLATFORMS[(system, machine)]
    except KeyError:
        raise RuntimeError(
            f"QEMU provider is not supported on {system} {machine} (supported: macOS arm64, Linux x86_64)"
        )


def digest(path):
    with path.open("rb") as source:
        result = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
        return result.hexdigest()


def fingerprint(config):
    root = Path(config["root"])
    identities = {}
    for key in ("kernel", "initrd", "disk"):
        path = (root / config[key]).resolve(strict=True)
        identities[key] = digest(path)
        config[key] = str(path)
    for item in config["fingerprint_inputs"]:
        path = (root / item).resolve(strict=True)
        paths = sorted(path.rglob("*")) if path.is_dir() else [path]
        for entry in paths:
            if entry.is_symlink():
                raise ValueError("Fingerprint inputs must resolve to explicit regular files")
            if entry.is_file():
                identities[str(entry)] = digest(entry)
    disk = json.loads(subprocess.check_output(
        ["qemu-img", "info", "--backing-chain", "--output=json", config["disk"]], text=True
    ))
    if len(disk) != 1 or disk[0]["format"] != "qcow2" or disk[0].get("snapshots"):
        raise ValueError("The base disk must be standalone QCOW2 without internal snapshots")
    program = Path(__file__).resolve()
    config["program"] = str(program)
    identities["runtime"] = digest(next(path for path in (program.with_name("index.js"), program.with_name("index.ts"))
                                        if path.is_file() and (path.suffix == ".ts" or not (program.parent / "scripts").exists())))
    host_info = host_platform()
    if platform.system() == "Linux":
        kvm = Path("/dev/kvm")
        if not kvm.exists() or not os.access(kvm, os.R_OK | os.W_OK):
            raise RuntimeError("/dev/kvm is unavailable or not readable/writable by the current user")
        host_version = f"linux-{platform.release()}"
    else:
        host_version = subprocess.check_output(["sw_vers", "-buildVersion"], text=True).strip()
    config["identity"] = {
        "files": identities,
        "host": host_version,
        "qemu": subprocess.check_output([host_info["qemu_bin"], "--version"], text=True).splitlines()[0],
        "provider": digest(Path(__file__)),
    }
    return config


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def create_overlay(backing, target):
    subprocess.run(
        ["qemu-img", "create", "-f", "qcow2", "-b", str(backing), "-F", "qcow2", str(target)],
        check=True, stdout=subprocess.DEVNULL,
    )


def rebase_overlay(image, base_disk):
    subprocess.run(
        ["qemu-img", "rebase", "-f", "qcow2", "-b", str(base_disk), "-F", "qcow2", str(image)],
        check=True, stdout=subprocess.DEVNULL,
    )


def clone_file(source, destination):
    system = platform.system()
    if system == "Darwin":
        result = subprocess.run(["cp", "-c", str(source), str(destination)], capture_output=True)
        if result.returncode == 0:
            return
    elif system == "Linux":
        result = subprocess.run(
            ["cp", "--reflink=auto", "--sparse=always", str(source), str(destination)],
            capture_output=True,
        )
        if result.returncode == 0:
            return
    shutil.copyfile(source, destination)


class Machine:
    def __init__(
        self,
        stack,
        config,
        image,
        control_dir,
        incoming=False,
        mock_data_port=None,
        ram_path=None,
        ram_share=False,
    ):
        qmp = Path(control_dir) / "qmp"
        services = {"cdp": config["cdp_port"], "http": config["app_port"]}
        if config.get("guest_adapter_port") is not None:
            services["adapter"] = config["guest_adapter_port"]
        self.ports = {}
        for name in services:
            port = free_port()
            while port in self.ports.values():
                port = free_port()
            self.ports[name] = port
        net_options = [
            f"hostfwd=tcp:127.0.0.1:{self.ports[name]}-10.0.2.15:{guest}"
            for name, guest in services.items()
        ]
        if mock_data_port is not None and config.get("mocks"):
            mocks = config["mocks"]
            guest_host = mocks.get("guest_host", "10.0.2.100")
            guest_port = mocks.get("guest_port", 9300)
            bridge_bin = mocks.get("bridge_bin")
            if bridge_bin and Path(bridge_bin).is_file():
                bridge_cmd = f"{bridge_bin} _tcp-bridge 127.0.0.1:{mock_data_port}"
            else:
                mock_script = Path(__file__).resolve().with_name("mock_server.py")
                bridge_cmd = f"{sys.executable} {mock_script} --bridge 127.0.0.1 {mock_data_port}"
            net_options.append(f"guestfwd=tcp:{guest_host}:{guest_port}-cmd:{bridge_cmd}")
        forwards = ",".join(net_options)
        host_info = host_platform()
        machine_args = list(host_info["machine_args"])
        ram_args = []
        self.use_shared_ram = ram_path is not None
        if ram_path is not None:
            idx = machine_args.index("-machine") + 1
            machine_args[idx] = f"{machine_args[idx]},memory-backend=mem0"
            share_mode = "on" if ram_share else "off"
            ram_args = [
                "-object",
                f"memory-backend-file,id=mem0,size={config['memory_mib']}M,mem-path={ram_path},share={share_mode}",
            ]
        log = stack.enter_context(tempfile.TemporaryFile())
        self.process = subprocess.Popen([
            host_info["qemu_bin"], *machine_args,
            "-m", str(config["memory_mib"]), *ram_args, "-smp", str(config["cpus"]),
            "-display", "none", "-serial", f"file:{control_dir}/serial",
            *(["-incoming", "defer"] if incoming else ["-S"]),
            "-kernel", config["kernel"],
            "-initrd", config["initrd"], "-append", config["kernel_args"],
            "-blockdev", f"driver=qcow2,node-name=disk,file.driver=file,file.filename={image}",
            "-device", f"{host_info['blk_device']},drive=disk",
            "-device", f"{host_info['net_device']},netdev=net",
            "-netdev", "user,id=net,restrict=on," + forwards,
            "-qmp", f"unix:{qmp},server=on,wait=off",
        ], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        stack.callback(self.close)
        stream = stack.enter_context(socket.socket(socket.AF_UNIX))
        deadline = time.monotonic() + 10
        while True:
            try:
                stream.connect(str(qmp))
                break
            except (ConnectionRefusedError, FileNotFoundError):
                if self.process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read().decode(errors="replace")[-1500:])
                if time.monotonic() >= deadline:
                    raise TimeoutError("QEMU control socket timed out")
                time.sleep(.025)
        stream.settimeout(60)
        self.control = stack.enter_context(stream.makefile("rwb"))
        json.loads(self.control.readline())
        self.qmp("qmp_capabilities")

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def qmp(self, name, **arguments):
        self.control.write(json.dumps({"execute": name, "arguments": arguments}).encode() + b"\n")
        self.control.flush()
        while True:
            response = json.loads(self.control.readline())
            if "error" in response:
                raise RuntimeError(f"{name}: {response['error']}")
            if "return" in response:
                return response["return"]

    def wait_migration(self, action):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            info = self.qmp("query-migrate")
            status = info.get("status")
            if status == "completed":
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"QEMU snapshot {action} {status}: {info}")
            time.sleep(.025)
        raise TimeoutError(f"QEMU snapshot {action} timed out")

    def save_state(self, path):
        self.qmp("stop")
        if self.use_shared_ram:
            self.qmp(
                "migrate-set-capabilities",
                capabilities=[{"capability": "x-ignore-shared", "state": True}],
            )
        self.qmp("migrate-set-parameters", **{"max-bandwidth": 0})
        if USE_ZSTD_VMSTATE and ZSTD_BIN and not self.use_shared_ram:
            self.qmp("migrate", channels=[{
                "channel-type": "main",
                "addr": {
                    "transport": "exec",
                    "args": [
                        "/bin/sh",
                        "-c",
                        '"$1" -1 -T1 -q -f -o "$2.tmp" && mv -f "$2.tmp" "$2"',
                        "_",
                        ZSTD_BIN,
                        str(path),
                    ],
                },
            }])
            self.wait_migration("save")
            deadline = time.monotonic() + 30
            target = Path(path)
            while not target.is_file():
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for zstd snapshot {path} to finalize")
                time.sleep(0.01)
            return
        self.qmp("migrate", channels=[{
            "channel-type": "main",
            "addr": {"transport": "file", "filename": str(path), "offset": 0},
        }])
        self.wait_migration("save")

    def load_state(self, path):
        if self.use_shared_ram:
            self.qmp(
                "migrate-set-capabilities",
                capabilities=[{"capability": "x-ignore-shared", "state": True}],
            )
        if USE_ZSTD_VMSTATE and ZSTD_BIN and not self.use_shared_ram:
            self.qmp("migrate-incoming", channels=[{
                "channel-type": "main",
                "addr": {
                    "transport": "exec",
                    "args": [ZSTD_BIN, "-d", "-q", "-c", str(path)],
                },
            }])
        else:
            self.qmp("migrate-incoming", channels=[{
                "channel-type": "main",
                "addr": {"transport": "file", "filename": str(path), "offset": 0},
            }])
        self.wait_migration("load")

    def shutdown(self):
        if self.process.poll() is None:
            try:
                self.qmp("quit")
                self.process.wait(timeout=10)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                self.close()


@contextmanager
def leased_directory(cache, prefix):
    with tempfile.TemporaryDirectory(dir=cache, prefix=prefix) as temporary:
        directory = Path(temporary)
        with (directory / ".lease").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            yield directory


def prune_abandoned(cache):
    if not cache.is_dir() or shutil.which("lsof") is None:
        return []
    removed = []
    for path in cache.iterdir():
        if not path.name.startswith(("guest-", "staging-")) or path.is_symlink() or not path.is_dir():
            continue
        try:
            if time.time() - path.stat().st_mtime < 3600:
                continue
            with (path / ".lease").open("a") as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # A VM can outlive a force-killed worker. Keep its image while it owns an open file.
                files = [str(entry) for entry in path.rglob("*") if entry.is_file() and entry.name != ".lease"]
                if files:
                    result = subprocess.run(["lsof", "-t", "--", *files], capture_output=True, timeout=10)
                    if result.returncode != 1 or result.stdout or result.stderr:
                        continue
                shutil.rmtree(path)
                removed.append(path.name)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return removed


class Worker:
    def __init__(self, stack, config):
        self.config = config
        self.cache = Path(config["cache"])
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.cache.stat()
        if self.cache.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("QEMU cache directory must be owned by the current user with mode 0700")
        if config["no_cache"]:
            self.cache = Path(config["run_id"]) / "snapshots"
            self.cache.mkdir(mode=0o700, exist_ok=True)
        self.stack = stack
        self.guest = None
        self.serial_path = None
        self.failed_serial = ""
        self.locks = {}
        self.lock_modes = {}
        self.entries = {}
        self.booted_key = None
        self.ram_path = None
        self.writable_ram = False
        self.active_lock = None
        self.slot = None
        self.run_id = config["run_id"]
        self.mock_server = None
        if config.get("mocks"):
            import importlib.util
            mock_path = Path(__file__).resolve().with_name("mock_server.py")
            spec = importlib.util.spec_from_file_location("pinball_mock_server", mock_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.mock_server = module.MockServer(config["mocks"])
            stack.callback(self.mock_server.close)
        self.validate_space()

    def validate_space(self):
        if shutil.disk_usage(self.cache).free < self.config["minimum_free_gib"] * 1024**3:
            raise RuntimeError("QEMU cache volume is below the configured free-space reserve")

    def stop(self):
        if self.guest:
            self.guest.close()
            self.guest = None
        if self.active_lock is not None:
            try:
                if not self.active_lock.closed:
                    fcntl.flock(self.active_lock, fcntl.LOCK_UN)
                    self.active_lock.close()
            except (OSError, ValueError):
                pass
            self.active_lock = None
        self.booted_key = None
        self.ram_path = None
        self.writable_ram = False

    def validate_key(self, key):
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Invalid cache key")

    def is_cached_artifact(self, key):
        artifact = self.cache / key
        try:
            metadata = json.loads((artifact / "metadata.json").read_text())
            return (
                metadata.get("key") == key
                and metadata.get("format") == SNAPSHOT_FORMAT
                and (artifact / "disk.qcow2").is_file()
                and (artifact / "vmstate.bin").is_file()
                and (not USE_MMAP_RAM or (artifact / "ram.bin").is_file())
            )
        except (OSError, ValueError, KeyError):
            return False

    def release_lock(self, key):
        handle = self.locks.pop(key, None)
        self.lock_modes.pop(key, None)
        if handle is not None:
            try:
                if not handle.closed:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    handle.close()
            except (OSError, ValueError):
                pass

    def acquire_lock(self, key, name, exclusive):
        target_mode = "ex" if exclusive else "sh"
        current_mode = self.lock_modes.get(key)
        if current_mode == target_mode:
            return
        if current_mode == "ex" and not exclusive:
            fcntl.flock(self.locks[key], fcntl.LOCK_SH)
            self.lock_modes[key] = "sh"
            return
        if current_mode == "sh" and exclusive:
            held_keys = list(self.locks.keys())
            index = held_keys.index(key)
            for held_key in reversed(held_keys[index:]):
                self.release_lock(held_key)
        lock = (self.cache / (key + ".lock")).open("a")
        flag = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        deadline = time.monotonic() + self.config["timeout_seconds"]
        while True:
            try:
                fcntl.flock(lock, flag | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    lock.close()
                    raise TimeoutError(f"Waiting for snapshot lock timed out for {name}")
                time.sleep(.05)
        self.locks[key] = lock
        self.lock_modes[key] = target_mode

    def lookup(self, entries):
        # Acquire shared locks in ancestor order on cached snapshots only.
        # Missing branches are released here and locked exclusively only while built.
        hits, failed = [], None
        for item in entries:
            key = item["key"]
            self.validate_key(key)
            self.entries[key] = item
            self.acquire_lock(key, item["name"], exclusive=False)
            if self.failure_path(key).is_file():
                failed = self.failure_path(key).read_text()
                self.release_lock(key)
                break
            if self.is_cached_artifact(key):
                hits.append(key)
            else:
                self.release_lock(key)
        return {"hits": hits, "failure": failed}

    def lock_build(self, entry):
        key = entry["key"]
        name = entry["name"]
        invalidated = bool(entry.get("invalidated", False))
        self.validate_key(key)
        self.entries[key] = entry
        if invalidated:
            self.acquire_lock(key, name, exclusive=True)
            if self.failure_path(key).is_file():
                failure = self.failure_path(key).read_text()
                self.release_lock(key)
                return {"status": "failed", "failure": failure}
            return {"status": "build"}
        if self.lock_modes.get(key) == "ex":
            if self.failure_path(key).is_file():
                failure = self.failure_path(key).read_text()
                self.release_lock(key)
                return {"status": "failed", "failure": failure}
            if self.is_cached_artifact(key):
                self.acquire_lock(key, name, exclusive=False)
                return {"status": "hit"}
            return {"status": "build"}
        if self.lock_modes.get(key) == "sh":
            if self.failure_path(key).is_file():
                failure = self.failure_path(key).read_text()
                self.release_lock(key)
                return {"status": "failed", "failure": failure}
            if self.is_cached_artifact(key):
                return {"status": "hit"}
            held_keys = list(self.locks.keys())
            index = held_keys.index(key)
            for held_key in reversed(held_keys[index:]):
                self.release_lock(held_key)
        lock = (self.cache / (key + ".lock")).open("a")
        deadline = time.monotonic() + self.config["timeout_seconds"]
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                if self.failure_path(key).is_file():
                    failure = self.failure_path(key).read_text()
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    lock.close()
                    return {"status": "failed", "failure": failure}
                if self.is_cached_artifact(key):
                    self.locks[key] = lock
                    self.lock_modes[key] = "sh"
                    return {"status": "hit"}
                fcntl.flock(lock, fcntl.LOCK_UN)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    lock.close()
                    raise TimeoutError(f"Waiting for snapshot lock timed out for {name}")
                time.sleep(.05)
        self.locks[key] = lock
        self.lock_modes[key] = "ex"
        if self.failure_path(key).is_file():
            failure = self.failure_path(key).read_text()
            self.release_lock(key)
            return {"status": "failed", "failure": failure}
        if self.is_cached_artifact(key):
            self.acquire_lock(key, name, exclusive=False)
            return {"status": "hit"}
        return {"status": "build"}

    def failure_path(self, key):
        return Path(self.run_id) / f"failed-{key}"

    def verification_path(self, key):
        return Path(self.run_id) / f"verified-{key}"

    def vmstate_fingerprint(self, path):
        info = path.stat()
        return {"ino": info.st_ino, "mtime_ns": info.st_mtime_ns, "size": info.st_size}

    def mark_verified(self, key, vmstate, expected_sha256, ram=None, expected_ram=None):
        marker = self.verification_path(key)
        temp = marker.with_suffix(f".{os.getpid()}.tmp")
        payload = {"sha256": expected_sha256, **self.vmstate_fingerprint(vmstate)}
        if ram is not None:
            payload["ram"] = {"sha256": expected_ram, **self.vmstate_fingerprint(ram)}
        temp.write_text(json.dumps(payload))
        temp.replace(marker)

    def is_verified(self, key, vmstate, expected_sha256, ram=None, expected_ram=None):
        try:
            recorded = json.loads(self.verification_path(key).read_text())
        except (OSError, ValueError):
            return False
        expected = {"sha256": expected_sha256, **self.vmstate_fingerprint(vmstate)}
        if ram is not None:
            expected["ram"] = {"sha256": expected_ram, **self.vmstate_fingerprint(ram)}
        return recorded == expected

    def reserve_slot(self):
        if self.slot is not None:
            return
        slot_root = Path(self.config["cache"])
        deadline = time.monotonic() + self.config["timeout_seconds"]
        while time.monotonic() < deadline:
            for slot in range(self.config["max_concurrent"]):
                handle = (slot_root / f"slot-{slot}.lock").open("a")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    handle.close()
                else:
                    self.slot = self.stack.enter_context(handle)
                    return
            time.sleep(.05)
        raise TimeoutError("Waiting for a QEMU guest slot timed out")

    def serial_tail(self):
        if self.serial_path is None:
            return self.failed_serial
        try:
            with self.serial_path.open("rb") as stream:
                stream.seek(max(0, self.serial_path.stat().st_size - 4096))
                return stream.read(4096).decode("utf-8", errors="replace")
        except OSError:
            return ""

    def boot(self, key, writable_ram=False):
        self.failed_serial = ""
        self.serial_path = None
        self.reserve_slot()
        self.stop()
        self.validate_space()
        guest = ExitStack()
        ram_path = None
        ram_share = False
        try:
            guest_dir = Path(guest.enter_context(leased_directory(self.cache, "guest-")))
            image = guest_dir / "disk.qcow2"
            if key is None:
                backing = Path(self.config["disk"])
                vmstate = None
                if USE_MMAP_RAM and writable_ram:
                    ram_path = guest_dir / "ram.bin"
                    ram_share = True
            else:
                artifact = self.cache / key
                backing = artifact / "disk.qcow2"
                vmstate = artifact / "vmstate.bin"
                metadata = json.loads((artifact / "metadata.json").read_text())
                expected_vmstate = metadata.get("vmstate_sha256")
                if USE_MMAP_RAM:
                    artifact_ram = artifact / "ram.bin"
                    expected_ram = metadata.get("ram_sha256")
                    if (
                        metadata.get("key") != key
                        or metadata.get("format") != SNAPSHOT_FORMAT
                        or metadata.get("sha256") != digest(backing)
                        or not vmstate.is_file()
                        or not artifact_ram.is_file()
                        or not expected_vmstate
                        or not expected_ram
                    ):
                        raise RuntimeError(f"Snapshot {key} failed its integrity check")
                    if not self.is_verified(key, vmstate, expected_vmstate, artifact_ram, expected_ram):
                        if expected_vmstate != digest(vmstate) or expected_ram != digest(artifact_ram):
                            raise RuntimeError(f"Snapshot {key} failed its integrity check")
                        self.mark_verified(key, vmstate, expected_vmstate, artifact_ram, expected_ram)
                    if writable_ram:
                        ram_path = guest_dir / "ram.bin"
                        clone_file(artifact_ram, ram_path)
                        ram_share = True
                    else:
                        ram_path = artifact_ram
                        ram_share = False
                else:
                    if (
                        metadata.get("key") != key
                        or metadata.get("format") != SNAPSHOT_FORMAT
                        or metadata.get("sha256") != digest(backing)
                        or not vmstate.is_file()
                        or not expected_vmstate
                    ):
                        raise RuntimeError(f"Snapshot {key} failed its integrity check")
                    if not self.is_verified(key, vmstate, expected_vmstate):
                        if expected_vmstate != digest(vmstate):
                            raise RuntimeError(f"Snapshot {key} failed its integrity check")
                        self.mark_verified(key, vmstate, expected_vmstate)
            create_overlay(backing, image)
            control_dir = Path(guest.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="pb-")))
            self.serial_path = control_dir / "serial"
            mock_data_port = self.mock_server.data_port if self.mock_server else None
            self.machine = Machine(
                guest,
                self.config,
                image,
                control_dir,
                incoming=(vmstate is not None),
                mock_data_port=mock_data_port,
                ram_path=ram_path,
                ram_share=ram_share,
            )
            if vmstate is not None:
                self.machine.load_state(vmstate)
            self.machine.qmp("cont")
        except BaseException:
            self.failed_serial = self.serial_tail()
            self.serial_path = None
            guest.close()
            raise
        self.loaded_snapshot = key is not None
        self.booted_key = key
        self.image = image
        self.ram_path = ram_path
        self.writable_ram = bool(writable_ram)
        self.guest = guest
        endpoints = {name: f"http://127.0.0.1:{port}" for name, port in self.machine.ports.items()}
        if self.mock_server is not None:
            endpoints["mockControl"] = f"http://127.0.0.1:{self.mock_server.control_port}"
        return endpoints

    def estimate(self, key):
        candidate = self.entries[key]
        entries = inventory(self.cache)
        used = sum(item["accounted_bytes"] for item in entries if item["key"] != key)
        limit = quota_bytes(self.config)
        compatible = [
            item for item in entries
            if item.get("fingerprints", {}).get("environment")
            == candidate["fingerprints"]["environment"]
            and item.get("fingerprints", {}).get("project") == candidate["fingerprints"]["project"]
        ]
        prior = max(
            (item for item in compatible if item["name"] == candidate["name"]),
            key=lambda item: (item["key"] == key, item.get("created_unix", 0)),
            default=None,
        )
        if prior is None:
            prior = next((item for item in compatible if item["key"] == candidate["parent"]), None)
        return {
            "remaining_quota_bytes": max(0, limit - used),
            "estimated_bytes": prior["accounted_bytes"] if prior else None,
            "basis": prior["name"] if prior else None,
        }

    def save(self, key):
        if (
            self.lock_modes.get(key) != "ex"
            or self.guest is None
            or (USE_MMAP_RAM and (not self.writable_ram or self.ram_path is None))
        ):
            raise ValueError("Snapshot creation requires its exclusive lock and an active guest with writable RAM")
        self.validate_space()
        metadata = dict(self.entries[key])
        metadata["format"] = SNAPSHOT_FORMAT
        metadata["created_unix"] = time.time()
        artifact = self.cache / key
        try:
            with leased_directory(self.cache, "staging-") as staging:
                pending = staging / "artifact"
                pending.mkdir()
                vmstate = pending / "vmstate.bin"
                self.machine.save_state(vmstate)
                self.machine.shutdown()
                if self.loaded_snapshot:
                    rebase_overlay(self.image, self.config["disk"])
                disk = pending / "disk.qcow2"
                self.image.rename(disk)
                ram = None
                if USE_MMAP_RAM:
                    ram = pending / "ram.bin"
                    self.ram_path.rename(ram)
                self.stop()
                metadata["sha256"] = digest(disk)
                metadata["vmstate_sha256"] = digest(vmstate)
                if ram is not None:
                    metadata["ram_sha256"] = digest(ram)
                    metadata["allocated_bytes"] = (
                        disk.stat().st_blocks * 512
                        + vmstate.stat().st_blocks * 512
                        + ram.stat().st_blocks * 512
                    )
                    metadata["vm_state_bytes"] = vmstate.stat().st_size + ram.stat().st_size
                else:
                    metadata["allocated_bytes"] = (
                        disk.stat().st_blocks * 512 + vmstate.stat().st_blocks * 512
                    )
                    metadata["vm_state_bytes"] = vmstate.stat().st_size
                # Serialize quota checks and publication across independent branches.
                with (self.cache / "quota.lock").open("a") as quota:
                    fcntl.flock(quota, fcntl.LOCK_EX)
                    self.publish(artifact, pending, metadata)
                    if ram is not None:
                        self.mark_verified(
                            key,
                            artifact / "vmstate.bin",
                            metadata["vmstate_sha256"],
                            artifact / "ram.bin",
                            metadata["ram_sha256"],
                        )
                    else:
                        self.mark_verified(key, artifact / "vmstate.bin", metadata["vmstate_sha256"])
                self.acquire_lock(key, metadata["name"], exclusive=False)
        finally:
            self.stop()

    def publish(self, artifact, pending, metadata):
        used = sum(item["accounted_bytes"] for item in inventory(self.cache)
                   if item["key"] != metadata["key"])
        candidate = metadata["allocated_bytes"]
        limit = quota_bytes(self.config)
        if used + candidate > limit:
            shortfall = used + candidate - limit
            raise RuntimeError(
                f"QEMU snapshot cache quota exceeded. Candidate {size(candidate)}, "
                f"used {size(used)} (excluding the entry being replaced), limit {size(limit)}. "
                f"Prune at least {size(shortfall)} or raise max_cache_gib."
            )
        manifest = pending / "metadata.json"
        manifest.write_text(json.dumps(metadata, sort_keys=True))
        for path in (pending / "disk.qcow2", pending / "vmstate.bin", pending / "ram.bin", manifest, pending):
            if not path.exists():
                continue
            with path.open("rb") if path.is_file() else directory_handle(path) as stream:
                os.fsync(stream.fileno())
        if artifact.exists():
            shutil.rmtree(artifact)
        pending.rename(artifact)
        with directory_handle(self.cache) as stream:
            os.fsync(stream.fileno())

    def unlock(self):
        for key, handle in self.locks.items():
            if key == self.booted_key and self.guest is not None:
                if self.lock_modes.get(key) != "sh":
                    fcntl.flock(handle, fcntl.LOCK_SH)
                self.active_lock = handle
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()
        self.locks.clear()
        self.lock_modes.clear()


class directory_handle:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDONLY)
        return self

    def fileno(self):
        return self.fd

    def __exit__(self, *_):
        os.close(self.fd)


def quota_bytes(config):
    return config["max_cache_gib"] * 1024**3


def size(value):
    return f"{value:,} bytes ({value / 1024**3:.2f} GiB)"


def vm_state_bytes(image):
    try:
        result = subprocess.run(
            ["qemu-img", "info", "--output=json", image], capture_output=True, check=True, timeout=10
        )
        snapshots = json.loads(result.stdout).get("snapshots", [])
        value = next((item.get("vm-state-size") for item in snapshots if item.get("name") == "pinball"), None)
        return value if type(value) is int and value >= 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def cache_stats(config, cache, entries):
    limit = quota_bytes(config)
    used = sum(item["accounted_bytes"] for item in entries)
    location = cache
    while not location.exists() and location != location.parent:
        location = location.parent
    try:
        free = shutil.disk_usage(location).free
    except OSError:
        free = None
    return {
        "accounted_bytes": used,
        "quota_bytes": limit,
        "remaining_quota_bytes": max(0, limit - used),
        "filesystem_free_bytes": free,
        "snapshot_count": len(entries),
        "accounting": "Per-image allocated blocks. Conservative on APFS because clones can share blocks.",
    }


def inventory(cache, include_vm_state=False):
    entries = []
    for path in sorted(cache.iterdir()) if cache.is_dir() else []:
        if len(path.name) != 64 or any(c not in "0123456789abcdef" for c in path.name):
            continue
        try:
            metadata = json.loads((path / "metadata.json").read_text())
            if not isinstance(metadata, dict) or metadata.get("key") != path.name or not isinstance(metadata.get("name"), str):
                continue
            image = path / "disk.qcow2"
            vmstate = path / "vmstate.bin"
            ram = path / "ram.bin"
            metadata["allocated_bytes"] = (
                image.stat().st_blocks * 512
                + (vmstate.stat().st_blocks * 512 if vmstate.is_file() else 0)
                + (ram.stat().st_blocks * 512 if ram.is_file() else 0)
            )
            metadata["accounted_bytes"] = metadata["allocated_bytes"]
            if vmstate.is_file():
                metadata["vm_state_bytes"] = vmstate.stat().st_size + (ram.stat().st_size if ram.is_file() else 0)
            elif include_vm_state and metadata.get("vm_state_bytes") is None:
                metadata["vm_state_bytes"] = vm_state_bytes(image)
            entries.append(metadata)
        except (OSError, ValueError):
            continue
    return entries


def manage(config, operation, name):
    if operation not in ("list", "stats", "inspect", "invalidate", "prune", "clear"):
        raise ValueError(f"Unknown cache operation: {operation}")
    cache = Path(config["cache"])
    if cache.exists():
        info = cache.stat()
        if cache.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("QEMU cache directory must be owned by the current user with mode 0700")
    entries = inventory(cache, include_vm_state=operation in ("list", "inspect"))
    if operation == "stats":
        return cache_stats(config, cache, entries)
    keys = {item["key"] for item in entries if item["name"] == name}
    if operation == "list":
        return entries
    if operation == "inspect":
        return [item for item in entries if item["key"] in keys]
    if operation == "invalidate":
        count = -1
        while count != len(keys):
            count = len(keys)
            keys.update(item["key"] for item in entries if item.get("parent") in keys)
    else:
        # Prune cold artifacts oldest first until there is headroom for another snapshot.
        keys = {item["key"] for item in entries}
        if operation == "prune":
            total = sum(item["allocated_bytes"] for item in entries)
            target = config["max_cache_gib"] * 1024**3 // 2
            keys = set()
            for item in sorted(entries, key=lambda e: e.get("created_unix", 0)):
                if total <= target:
                    break
                keys.add(item["key"])
                total -= item["allocated_bytes"]
    removed, active = [], []
    for key in sorted(keys):
        with (cache / (key + ".lock")).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                active.append(key)
                continue
            item = cache / key
            if item.is_dir():
                shutil.rmtree(item)
                removed.append(key)
    orphaned = prune_abandoned(cache) if operation == "prune" else []
    return {"removed": removed, "active": active, "abandoned_removed": orphaned}


def main(config):
    if len(sys.argv) > 1 and sys.argv[1] == "fingerprint":
        print(json.dumps(fingerprint(config), sort_keys=True))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "cache":
        print(json.dumps(manage(config, sys.argv[2], sys.argv[3]), sort_keys=True))
        return
    with ExitStack() as stack:
        worker = Worker(stack, config)
        stack.callback(worker.unlock)
        stack.callback(worker.stop)
        for line in sys.stdin:
            try:
                message = json.loads(line)
                command = message["command"]
                result = None
                if command == "lookup":
                    result = worker.lookup(message["entries"])
                elif command == "lock_build":
                    result = worker.lock_build(message["entry"])
                elif command == "estimate":
                    result = worker.estimate(message["key"])
                elif command == "boot":
                    result = worker.boot(message.get("key"), writable_ram=bool(message.get("writable_ram", False)))
                elif command == "guest-exit":
                    result = worker.machine.process.poll()
                elif command == "serial-tail":
                    result = worker.serial_tail()
                elif command == "save":
                    worker.save(message["key"])
                elif command == "failed":
                    worker.failure_path(message["key"]).write_text(message["name"])
                elif command == "unlock":
                    worker.unlock()
                else:
                    raise ValueError("Unknown QEMU worker command")
                print(json.dumps({"result": result}), flush=True)
            except Exception as error:
                print(json.dumps({"error": str(error)}), flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main(json.loads(sys.stdin.readline()))
