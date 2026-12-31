"""Private worker protocol for Pinball's QEMU provider (macOS HVF and Linux KVM)."""
import atexit
from contextlib import ExitStack, contextmanager
import ctypes
import ctypes.util
import fcntl
import hashlib
import http.client
import stat
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
FINGERPRINT_CACHE_VERSION = 1


def strict_integrity():
    return os.environ.get("PINBALL_STRICT_INTEGRITY", "").strip().lower() in ("1", "true", "yes")


def _load_redactions():
    path = os.environ.get("PINBALL_REDACT_FILE") or ""
    if not path:
        raw_options = os.environ.get("PINBALL_RUN_OPTIONS") or ""
        if raw_options:
            try:
                opts = json.loads(raw_options)
                if isinstance(opts, dict) and isinstance(opts.get("redactFile"), str):
                    path = opts["redactFile"]
            except ValueError:
                pass
    if not path:
        return []
    try:
        lines = [line.rstrip("\r") for line in Path(path).read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []
    return sorted((line for line in lines if line), key=len, reverse=True)


def _sanitize_url_match(match):
    raw = match.group(0)
    try:
        parsed = urlsplit(raw)
        if not parsed.scheme or not parsed.hostname:
            return "[URL]"
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return f"{parsed.scheme}://{host}{parsed.path}"
    except ValueError:
        return "[URL]"


def redact_text(value, secrets, is_url_field=False):
    out = value
    for secret in secrets:
        out = out.replace(secret, "[REDACTED]")
    out = _CTRL_RE.sub("", out)
    if "http://" in out or "https://" in out:
        out = _URL_RE.sub(_sanitize_url_match, out)
    if is_url_field:
        for sep in ("?", "#"):
            idx = out.find(sep)
            if idx != -1:
                out = out[:idx]
    return out


def redact_value(value, secrets, key=None):
    if isinstance(value, str):
        is_url_field = isinstance(key, str) and key.lower() in ("path", "url")
        return redact_text(value, secrets, is_url_field=is_url_field)
    if isinstance(value, dict):
        return {
            redact_text(str(k), secrets): redact_value(v, secrets, key=str(k))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_value(item, secrets) for item in value]
    return value


class Tracer:
    def __init__(self, trace_dir=None, secrets=None):
        trace_dir = os.environ.get("PINBALL_TRACE_DIR") if trace_dir is None else trace_dir
        self.file = None
        self.pid = os.getpid()
        self.secrets = []
        if trace_dir:
            self.secrets = _load_redactions() if secrets is None else sorted(
                (s for s in secrets if s), key=len, reverse=True
            )
            try:
                Path(trace_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
                trace_path = Path(trace_dir) / f"qemu-{self.pid}.jsonl"
                fd = os.open(str(trace_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                self.file = os.fdopen(fd, "a", encoding="utf-8")
                atexit.register(self.close)
            except OSError:
                self.file = None

    def close(self):
        if self.file is not None:
            try:
                self.file.flush()
                self.file.close()
            except OSError:
                pass
            self.file = None

    @contextmanager
    def span(self, name, cat="qemu", **args):
        if self.file is None:
            yield args
            return
        ts_us = time.time_ns() // 1000
        start_ns = time.monotonic_ns()
        try:
            yield args
        finally:
            dur_us = (time.monotonic_ns() - start_ns) // 1000
            try:
                self.file.write(json.dumps({
                    "cat": redact_text(cat, self.secrets),
                    "name": redact_text(name, self.secrets),
                    "ts_us": ts_us,
                    "dur_us": dur_us,
                    "pid": self.pid,
                    "tid": 0,
                    "args": redact_value(args, self.secrets),
                }) + "\n")
                self.file.flush()
            except OSError:
                pass


TRACE = Tracer()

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


def _is_int(value):
    return type(value) is int


def file_fingerprint(path):
    info = path.stat()
    return {
        "dev": info.st_dev,
        "ino": info.st_ino,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "size": info.st_size,
    }


def _matches_file_fingerprint(entry, fp):
    return (
        isinstance(entry, dict)
        and _is_int(entry.get("dev"))
        and _is_int(entry.get("ino"))
        and _is_int(entry.get("mtime_ns"))
        and _is_int(entry.get("ctime_ns"))
        and _is_int(entry.get("size"))
        and entry["dev"] == fp["dev"]
        and entry["ino"] == fp["ino"]
        and entry["mtime_ns"] == fp["mtime_ns"]
        and entry["ctime_ns"] == fp["ctime_ns"]
        and entry["size"] == fp["size"]
    )


def _atomic_write_json(path, payload, mode=0o600):
    temp = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
        with directory_handle(path.parent) as stream:
            os.fsync(stream.fileno())
    except BaseException:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise


def _check_private_dir(path):
    info = path.stat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("QEMU cache directory must be owned by the current user with mode 0700")


def cached_digest(path, cache_map, dirty_map=None):
    fp = file_fingerprint(path)
    key = str(path)
    entry = None if strict_integrity() else cache_map.get(key)
    if (
        isinstance(entry, dict)
        and _matches_file_fingerprint(entry, fp)
        and isinstance(entry.get("sha256"), str)
        and _HEX64_RE.match(entry["sha256"]) is not None
    ):
        return entry["sha256"]
    value = digest(path)
    record = {**fp, "sha256": value}
    cache_map[key] = record
    if dirty_map is not None:
        dirty_map[key] = record
    return value


def _parse_fingerprint_cache(cache_file):
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and data.get("version") == FINGERPRINT_CACHE_VERSION
            and isinstance(data.get("entries"), dict)
        ):
            return data["entries"]
    except (OSError, ValueError):
        pass
    return {}


def load_fingerprint_cache(config):
    cache_dir = config.get("cache")
    if not cache_dir:
        return None, {}
    cache_path = Path(cache_dir)
    if cache_path.exists():
        try:
            _check_private_dir(cache_path)
        except (OSError, ValueError):
            return None, {}
    cache_file = cache_path / ".fingerprint-cache.json"
    if strict_integrity():
        return cache_file, {}
    return cache_file, _parse_fingerprint_cache(cache_file)


def save_fingerprint_cache(cache_file, cache_map, dirty_map=None):
    if cache_file is None:
        return
    updates = cache_map if dirty_map is None else dirty_map
    if not updates:
        return
    try:
        cache_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_private_dir(cache_file.parent)
        lock_file = cache_file.with_name(".fingerprint-cache.lock")
        with lock_file.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            merged = _parse_fingerprint_cache(cache_file)
            merged.update(updates)
            _atomic_write_json(
                cache_file,
                {"version": FINGERPRINT_CACHE_VERSION, "entries": merged},
                mode=0o600,
            )
    except (OSError, ValueError):
        pass


def fingerprint(config):
    root = Path(config["root"])
    identities = {}
    fp_cache_file, fp_cache = load_fingerprint_cache(config)
    fp_dirty = {}
    with TRACE.span("fingerprint.base_files", cat="fingerprint") as fp_args:
        sizes = {}
        for key in ("kernel", "initrd", "disk"):
            path = (root / config[key]).resolve(strict=True)
            sizes[key] = path.stat().st_size
            with TRACE.span(f"fingerprint.digest_{key}", cat="fingerprint", size_bytes=sizes[key]):
                identities[key] = cached_digest(path, fp_cache, fp_dirty)
            config[key] = str(path)
        fp_args["sizes"] = sizes
    with TRACE.span("fingerprint.inputs", cat="fingerprint") as in_args:
        file_count = 0
        total_bytes = 0
        for item in config["fingerprint_inputs"]:
            path = (root / item).resolve(strict=True)
            paths = sorted(path.rglob("*")) if path.is_dir() else [path]
            for entry in paths:
                if entry.is_symlink():
                    raise ValueError("Fingerprint inputs must resolve to explicit regular files")
                if entry.is_file():
                    file_count += 1
                    total_bytes += entry.stat().st_size
                    identities[str(entry)] = cached_digest(entry, fp_cache, fp_dirty)
        in_args["files"] = file_count
        in_args["bytes"] = total_bytes
    save_fingerprint_cache(fp_cache_file, fp_cache, fp_dirty)
    with TRACE.span("fingerprint.qemu_img_info", cat="fingerprint"):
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
    with TRACE.span("fingerprint.host_versions", cat="fingerprint"):
        if platform.system() == "Linux":
            kvm = Path("/dev/kvm")
            if not kvm.exists() or not os.access(kvm, os.R_OK | os.W_OK):
                raise RuntimeError("/dev/kvm is unavailable or not readable/writable by the current user")
            host_version = f"linux-{platform.release()}"
        else:
            host_version = subprocess.check_output(["sw_vers", "-buildVersion"], text=True).strip()
        qemu_version = subprocess.check_output([host_info["qemu_bin"], "--version"], text=True).splitlines()[0]
    config["identity"] = {
        "files": identities,
        "host": host_version,
        "qemu": qemu_version,
        "provider": digest(Path(__file__)),
    }
    return config


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _overlay_template_valid(template, sidecar, backing):
    if not template.is_file() or not sidecar.is_file():
        return False
    try:
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        return (
            isinstance(meta, dict)
            and meta.get("backing") == str(backing)
            and _matches_file_fingerprint(meta.get("backing_fp"), file_fingerprint(backing))
            and _matches_file_fingerprint(meta.get("template_fp"), file_fingerprint(template))
        )
    except (OSError, ValueError):
        return False


def _prepare_overlay_template(template, sidecar, backing):
    temp_tmpl = template.with_name(f"{template.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        create_overlay(backing, temp_tmpl)
        with temp_tmpl.open("rb") as stream:
            os.fsync(stream.fileno())
        temp_tmpl.replace(template)
        with directory_handle(template.parent) as stream:
            os.fsync(stream.fileno())
        _atomic_write_json(
            sidecar,
            {
                "backing": str(backing),
                "backing_fp": file_fingerprint(backing),
                "template_fp": file_fingerprint(template),
            },
            mode=0o600,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        try:
            if temp_tmpl.exists():
                temp_tmpl.unlink()
        except OSError:
            pass
        return False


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


def _load_darwin_clonefile():
    if platform.system() != "Darwin":
        return None
    try:
        libc_path = ctypes.util.find_library("c")
        if not libc_path:
            return None
        libc = ctypes.CDLL(libc_path, use_errno=True)
        fn = libc.clonefile
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        fn.restype = ctypes.c_int
        return fn
    except (OSError, AttributeError):
        return None


_DARWIN_CLONEFILE = _load_darwin_clonefile()


def clone_file(source, destination):
    system = platform.system()
    if system == "Darwin":
        if _DARWIN_CLONEFILE is not None:
            try:
                if _DARWIN_CLONEFILE(os.fsencode(source), os.fsencode(destination), 0) == 0:
                    return
            except (OSError, TypeError, ValueError):
                pass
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


def ensure_overlay_template(cache, key, backing):
    """Best-effort, non-blocking APFS overlay template creation (avoids concurrent qemu-img races)."""
    template = Path(cache) / key / "overlay-template.qcow2"
    sidecar = Path(cache) / key / "overlay-template.json"
    if _overlay_template_valid(template, sidecar, backing):
        return template
    lock_path = Path(cache) / f"{key}.overlay.lock"
    try:
        with lock_path.open("a") as lock_handle:
            try:
                fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return template if _overlay_template_valid(template, sidecar, backing) else None
            if not _overlay_template_valid(template, sidecar, backing):
                if not _prepare_overlay_template(template, sidecar, backing):
                    return None
            return template if _overlay_template_valid(template, sidecar, backing) else None
    except OSError:
        return template if _overlay_template_valid(template, sidecar, backing) else None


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
        if config.get("helper_port") is not None:
            services["helper"] = config["helper_port"]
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
        with TRACE.span(
            "qemu.process_start",
            incoming=incoming,
            shared_ram=self.use_shared_ram,
        ) as start_args:
            blockdev = f"driver=qcow2,node-name=disk,file.driver=file,file.filename={image}"
            log = stack.enter_context(tempfile.TemporaryFile())
            self.process = subprocess.Popen([
                host_info["qemu_bin"], *machine_args,
                "-m", str(config["memory_mib"]), *ram_args, "-smp", str(config["cpus"]),
                "-display", "none", "-serial", f"file:{control_dir}/serial",
                *(["-incoming", "defer"] if incoming else ["-S"]),
                "-kernel", config["kernel"],
                "-initrd", config["initrd"], "-append", config["kernel_args"],
                "-blockdev", blockdev,
                "-device", f"{host_info['blk_device']},drive=disk",
                "-device", f"{host_info['net_device']},netdev=net",
                "-netdev", "user,id=net,restrict=on," + forwards,
                "-qmp", f"unix:{qmp},server=on,wait=off",
            ], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            stack.callback(self.close)
            stream = stack.enter_context(socket.socket(socket.AF_UNIX))
            deadline = time.monotonic() + 10
            polls = 0
            poll_delay = 0.002
            while True:
                polls += 1
                try:
                    stream.connect(str(qmp))
                    break
                except (ConnectionRefusedError, FileNotFoundError):
                    if self.process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace")[-1500:])
                    if time.monotonic() >= deadline:
                        raise TimeoutError("QEMU control socket timed out")
                    time.sleep(poll_delay)
                    poll_delay = min(0.01, poll_delay * 1.5)
            start_args["polls"] = polls
            stream.settimeout(60)
            self.raw_socket = stream
            self.control = stack.enter_context(stream.makefile("rwb"))
            json.loads(self.control.readline())
            self.qmp("qmp_capabilities")

    def close(self, fast=False):
        if self.process.poll() is None:
            if fast:
                self.process.kill()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                return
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
        if action == "load" and getattr(self, "raw_socket", None) is not None:
            info = self.qmp("query-migrate")
            status = info.get("status")
            if status == "completed":
                info["_pinball_polls"] = 1
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"QEMU snapshot {action} {status}: {info}")
            events = 0
            try:
                while time.monotonic() < deadline:
                    remaining = max(0.05, deadline - time.monotonic())
                    self.raw_socket.settimeout(remaining)
                    raw = self.control.readline()
                    if not raw:
                        raise RuntimeError(f"QMP closed during snapshot {action}")
                    events += 1
                    msg = json.loads(raw)
                    if msg.get("event") == "MIGRATION":
                        ev_status = msg.get("data", {}).get("status")
                        if ev_status == "completed":
                            return {"status": "completed", "_pinball_polls": events}
                        if ev_status in ("failed", "cancelled"):
                            raise RuntimeError(f"QEMU snapshot {action} {ev_status}: {msg}")
            except socket.timeout:
                pass
            finally:
                try:
                    self.raw_socket.settimeout(60)
                except OSError:
                    pass
        polls = 0
        while time.monotonic() < deadline:
            polls += 1
            info = self.qmp("query-migrate")
            status = info.get("status")
            if status == "completed":
                info["_pinball_polls"] = polls
                return info
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"QEMU snapshot {action} {status}: {info}")
            time.sleep(.005)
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
        vmstate_bytes = Path(path).stat().st_size if Path(path).is_file() else None
        with TRACE.span("qemu.load_state", vmstate_bytes=vmstate_bytes, shared_ram=self.use_shared_ram) as args:
            caps = [{"capability": "events", "state": True}]
            if self.use_shared_ram:
                caps.append({"capability": "x-ignore-shared", "state": True})
            self.qmp("migrate-set-capabilities", capabilities=caps)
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
            info = self.wait_migration("load")
            args["polls"] = info.get("_pinball_polls") if isinstance(info, dict) else None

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
        self.ephemeral_disk = False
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

    def stop(self, release_slot=False):
        if self.guest:
            with TRACE.span("qemu.guest_dispose", booted_key=self.booted_key):
                if getattr(self, "machine", None) is not None and not self.writable_ram:
                    self.machine.close(fast=True)
                self.guest.close()
                self.guest = None
                self.machine = None
        if self.active_lock is not None:
            try:
                if not self.active_lock.closed:
                    fcntl.flock(self.active_lock, fcntl.LOCK_UN)
                    self.active_lock.close()
            except (OSError, ValueError):
                pass
            self.active_lock = None
        if release_slot and self.slot is not None:
            try:
                if not self.slot.closed:
                    fcntl.flock(self.slot, fcntl.LOCK_UN)
                    self.slot.close()
            except (OSError, ValueError):
                pass
            self.slot = None
        if release_slot and getattr(self, "mock_server", None) is not None:
            self.mock_server.set_scope({})
        self.booted_key = None
        self.ram_path = None
        self.writable_ram = False
        self.ephemeral_disk = False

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
        cache_dir = getattr(self, "cache", None)
        if cache_dir is not None:
            verified_dir = Path(cache_dir) / ".verified"
            verified_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            return verified_dir / f"{key}.json"
        return Path(self.run_id) / f"verified-{key}"

    def vmstate_fingerprint(self, path):
        return file_fingerprint(path)

    def mark_verified(self, key, vmstate, expected_sha256, ram=None, expected_ram=None, disk=None, expected_disk=None):
        marker = self.verification_path(key)
        payload = {"sha256": expected_sha256, **self.vmstate_fingerprint(vmstate)}
        if ram is not None:
            payload["ram"] = {"sha256": expected_ram, **self.vmstate_fingerprint(ram)}
        if disk is not None:
            payload["disk"] = {"sha256": expected_disk, **self.vmstate_fingerprint(disk)}
        _atomic_write_json(marker, payload, mode=0o600)

    def is_verified(self, key, vmstate, expected_sha256, ram=None, expected_ram=None, disk=None, expected_disk=None):
        if strict_integrity():
            return False
        try:
            recorded = json.loads(self.verification_path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(recorded, dict):
            return False
        expected = {"sha256": expected_sha256, **self.vmstate_fingerprint(vmstate)}
        if ram is not None:
            expected["ram"] = {"sha256": expected_ram, **self.vmstate_fingerprint(ram)}
        if disk is not None:
            expected["disk"] = {"sha256": expected_disk, **self.vmstate_fingerprint(disk)}
        return recorded == expected

    def reserve_slot(self):
        if self.slot is not None:
            return
        slot_root = Path(self.config["cache"])
        deadline = time.monotonic() + self.config["timeout_seconds"]
        with TRACE.span("qemu.reserve_slot", max_concurrent=self.config["max_concurrent"]) as args:
            waits = 0
            while time.monotonic() < deadline:
                for slot in range(self.config["max_concurrent"]):
                    handle = (slot_root / f"slot-{slot}.lock").open("a")
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        handle.close()
                    else:
                        self.slot = handle
                        args["slot"] = slot
                        args["waits"] = waits
                        return
                waits += 1
                time.sleep(.01)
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
                expected_disk = metadata.get("sha256")
                expected_vmstate = metadata.get("vmstate_sha256")
                with TRACE.span("qemu.integrity_check", key=key[:12], branch=metadata.get("name")) as ic_args:
                    if USE_MMAP_RAM:
                        artifact_ram = artifact / "ram.bin"
                        expected_ram = metadata.get("ram_sha256")
                        if (
                            metadata.get("key") != key
                            or metadata.get("format") != SNAPSHOT_FORMAT
                            or not backing.is_file()
                            or not vmstate.is_file()
                            or not artifact_ram.is_file()
                            or not expected_disk
                            or not expected_vmstate
                            or not expected_ram
                        ):
                            raise RuntimeError(f"Snapshot {key} failed its integrity check")
                        with TRACE.span("qemu.verified_check") as vc_args:
                            already_verified = self.is_verified(
                                key, vmstate, expected_vmstate, artifact_ram, expected_ram, backing, expected_disk
                            )
                            vc_args["hit"] = already_verified
                        ic_args["verified_hit"] = already_verified
                        if not already_verified:
                            with (self.cache / f"{key}.verify.lock").open("a") as vlock:
                                fcntl.flock(vlock, fcntl.LOCK_EX)
                                already_verified = self.is_verified(
                                    key, vmstate, expected_vmstate, artifact_ram, expected_ram, backing, expected_disk
                                )
                                ic_args["verified_hit_after_lock"] = already_verified
                                if not already_verified:
                                    with TRACE.span("qemu.digest_disk", size_bytes=backing.stat().st_size):
                                        disk_digest = digest(backing)
                                    with TRACE.span("qemu.digest_vmstate", size_bytes=vmstate.stat().st_size):
                                        vmstate_digest = digest(vmstate)
                                    with TRACE.span("qemu.digest_ram", size_bytes=artifact_ram.stat().st_size):
                                        ram_digest = digest(artifact_ram)
                                    if (
                                        expected_disk != disk_digest
                                        or expected_vmstate != vmstate_digest
                                        or expected_ram != ram_digest
                                    ):
                                        raise RuntimeError(f"Snapshot {key} failed its integrity check")
                                    self.mark_verified(
                                        key, vmstate, expected_vmstate, artifact_ram, expected_ram, backing, expected_disk
                                    )
                    else:
                        if (
                            metadata.get("key") != key
                            or metadata.get("format") != SNAPSHOT_FORMAT
                            or not backing.is_file()
                            or not vmstate.is_file()
                            or not expected_disk
                            or not expected_vmstate
                        ):
                            raise RuntimeError(f"Snapshot {key} failed its integrity check")
                        with TRACE.span("qemu.verified_check") as vc_args:
                            already_verified = self.is_verified(
                                key, vmstate, expected_vmstate, disk=backing, expected_disk=expected_disk
                            )
                            vc_args["hit"] = already_verified
                        ic_args["verified_hit"] = already_verified
                        if not already_verified:
                            with (self.cache / f"{key}.verify.lock").open("a") as vlock:
                                fcntl.flock(vlock, fcntl.LOCK_EX)
                                already_verified = self.is_verified(
                                    key, vmstate, expected_vmstate, disk=backing, expected_disk=expected_disk
                                )
                                ic_args["verified_hit_after_lock"] = already_verified
                                if not already_verified:
                                    with TRACE.span("qemu.digest_disk", size_bytes=backing.stat().st_size):
                                        disk_digest = digest(backing)
                                    with TRACE.span("qemu.digest_vmstate", size_bytes=vmstate.stat().st_size):
                                        vmstate_digest = digest(vmstate)
                                    if expected_disk != disk_digest or expected_vmstate != vmstate_digest:
                                        raise RuntimeError(f"Snapshot {key} failed its integrity check")
                                    self.mark_verified(
                                        key, vmstate, expected_vmstate, disk=backing, expected_disk=expected_disk
                                    )
                if USE_MMAP_RAM:
                    if writable_ram:
                        ram_path = guest_dir / "ram.bin"
                        with TRACE.span("qemu.clone_ram", size_bytes=artifact_ram.stat().st_size):
                            clone_file(artifact_ram, ram_path)
                        ram_share = True
                    else:
                        ram_path = artifact_ram
                        ram_share = False
            with TRACE.span("qemu.create_overlay", from_snapshot=(key is not None)):
                cloned = False
                if key is not None and platform.system() == "Darwin" and not strict_integrity():
                    template = ensure_overlay_template(self.cache, key, backing)
                    if template is not None and _overlay_template_valid(
                        template, self.cache / key / "overlay-template.json", backing
                    ):
                        try:
                            clone_file(template, image)
                            cloned = image.is_file()
                        except (OSError, subprocess.SubprocessError):
                            cloned = False
                if not cloned:
                    create_overlay(backing, image)
            control_dir = Path(guest.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="pb-")))
            self.serial_path = control_dir / "serial"
            mock_data_port = self.mock_server.data_port if self.mock_server else None
            # runtime/index.ts always passes writable_ram=True for snapshot builds on both
            # macOS and Linux, so writable_ram=False denotes a disposable leaf test clone.
            ephemeral_disk = not writable_ram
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
            with TRACE.span("qemu.cont"):
                self.machine.qmp("cont")
        except BaseException:
            self.failed_serial = self.serial_tail()
            self.serial_path = None
            guest.close()
            raise
        self.helper_unsafe = False
        self.loaded_snapshot = key is not None
        self.booted_key = key
        self.image = image
        self.ram_path = ram_path
        self.writable_ram = bool(writable_ram)
        self.ephemeral_disk = bool(ephemeral_disk)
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

    def run_helper(self, name, timeout):
        self.helper_unsafe = True
        with TRACE.span("helper.run", cat="guest") as args:
            result = {"status": "unconfirmed"}
            connection = None
            try:
                if type(timeout) is not int or not 1 <= timeout <= 120000:
                    return result
                fd = os.open(self.config["helper_token"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                        return result
                    token = source.read(65).decode("ascii")
                if not re.fullmatch(r"[0-9a-f]{64}", token):
                    return result
                connection = http.client.HTTPConnection("127.0.0.1", self.machine.ports["helper"], timeout=timeout / 1000 + 5)
                connection.request("POST", "/run", json.dumps({"name": name, "timeout": timeout}),
                                   {"Authorization": "Bearer " + token})
                response = connection.getresponse()
                if response.status == 200:
                    data = json.loads(response.read(513))
                    if data == {"status": "timeout"}:
                        result = data
                    elif isinstance(data, dict) and data.get("status") == "exit":
                        code = data.get("code")
                        if type(code) is int and -128 <= code <= 255:
                            result = {"status": "exit", "code": code}
            except (OSError, ValueError, KeyError, http.client.HTTPException):
                pass
            finally:
                if connection is not None:
                    connection.close()
                args["outcome"] = result["status"]
                if result["status"] != "unconfirmed":
                    self.helper_unsafe = False
            return result

    def save(self, key):
        if getattr(self, "helper_unsafe", False):
            raise RuntimeError("Helper cleanup could not be confirmed")
        if (
            self.lock_modes.get(key) != "ex"
            or self.guest is None
            or getattr(self, "ephemeral_disk", False)
            or (USE_MMAP_RAM and (not self.writable_ram or self.ram_path is None))
        ):
            raise ValueError("Snapshot creation requires its exclusive lock and an active guest with writable RAM and durable disk")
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
                with TRACE.span("qemu.save_state", branch=metadata.get("name")):
                    self.machine.save_state(vmstate)
                with TRACE.span("qemu.shutdown", branch=metadata.get("name")):
                    self.machine.shutdown()
                if self.loaded_snapshot:
                    with TRACE.span("qemu.rebase_overlay", branch=metadata.get("name")):
                        rebase_overlay(self.image, self.config["disk"])
                disk = pending / "disk.qcow2"
                self.image.rename(disk)
                ram = None
                if USE_MMAP_RAM:
                    ram = pending / "ram.bin"
                    self.ram_path.rename(ram)
                self.stop()
                with TRACE.span("qemu.save_digest", branch=metadata.get("name")):
                    metadata["sha256"] = digest(disk)
                    metadata["vmstate_sha256"] = digest(vmstate)
                    if ram is not None:
                        metadata["ram_sha256"] = digest(ram)
                if ram is not None:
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
                with TRACE.span("qemu.fsync_publish", branch=metadata.get("name")):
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
                                artifact / "disk.qcow2",
                                metadata["sha256"],
                            )
                        else:
                            self.mark_verified(
                                key,
                                artifact / "vmstate.bin",
                                metadata["vmstate_sha256"],
                                disk=artifact / "disk.qcow2",
                                expected_disk=metadata["sha256"],
                            )
                if platform.system() == "Darwin":
                    ensure_overlay_template(self.cache, key, artifact / "disk.qcow2")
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
            verified_marker = cache / ".verified" / f"{key}.json"
            if verified_marker.is_file():
                try:
                    verified_marker.unlink()
                except OSError:
                    pass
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
        with TRACE.span("qemu.worker_init"):
            worker = Worker(stack, config)
        stack.callback(worker.unlock)
        stack.callback(lambda: worker.stop(release_slot=True))
        for line in sys.stdin:
            try:
                message = json.loads(line)
                command = message["command"]
                result = None
                if command == "lookup":
                    with TRACE.span("qemu.lookup", count=len(message["entries"])):
                        result = worker.lookup(message["entries"])
                elif command == "lock_build":
                    with TRACE.span("qemu.lock_build", branch=message["entry"].get("name")) as args:
                        result = worker.lock_build(message["entry"])
                        args["status"] = result.get("status")
                elif command == "estimate":
                    result = worker.estimate(message["key"])
                elif command == "boot":
                    result = worker.boot(message.get("key"), writable_ram=bool(message.get("writable_ram", False)))
                elif command == "helper.run":
                    result = worker.run_helper(message["name"], message["timeout"])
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
                elif command == "stop":
                    worker.unlock()
                    worker.stop(release_slot=True)
                    if worker.mock_server is not None:
                        worker.mock_server.set_scope({})
                else:
                    raise ValueError("Unknown QEMU worker command")
                print(json.dumps({"result": result}), flush=True)
            except Exception as error:
                print(json.dumps({"error": str(error)}), flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main(json.loads(sys.stdin.readline()))
