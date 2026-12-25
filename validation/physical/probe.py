"""Verify persistent ARM64 VM CPU, RAM and disk cloning without guest networking."""
from contextlib import ExitStack, contextmanager
import gzip
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORK = ROOT / ".pinball/feasibility"
VERSION = "3.23.8"
ISO = f"alpine-virt-{VERSION}-aarch64.iso"


def checked(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def guest():
    WORK.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(WORK).free < 7 * 1024**3:
        raise RuntimeError("The experiment needs 1 GiB above the free-space reserve")
    base = "https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/aarch64"
    for name in (ISO, ISO + ".sha256"):
        if not (WORK / name).is_file():
            checked("curl", "-fsSLo", name, f"{base}/{name}", cwd=WORK)
    checked("shasum", "-a", "256", "-c", ISO + ".sha256", cwd=WORK)
    checked("bsdtar", "-xf", ISO, "boot/vmlinuz-virt", "boot/initramfs-virt", cwd=WORK)
    init = WORK / "pinball-probe"
    shutil.copyfile(HERE / "probe-init", init)
    init.chmod(0o755)
    archive = checked("cpio", "-o", "-H", "newc", cwd=WORK, input=b"pinball-probe\n", stdout=subprocess.PIPE).stdout
    (WORK / "probe-initramfs").write_bytes((WORK / "boot/initramfs-virt").read_bytes() + gzip.compress(archive))


def connect(path, process):
    deadline = time.monotonic() + 30
    stream = socket.socket(socket.AF_UNIX)
    while time.monotonic() < deadline and process.poll() is None:
        try:
            stream.connect(str(path))
            stream.settimeout(30)
            return stream
        except (ConnectionRefusedError, FileNotFoundError):
            time.sleep(.025)
    stream.close()
    raise RuntimeError(f"Unable to connect to {path}")


class Vm:
    def __init__(self, stack, directory, image, accelerator, extra=(), browser=False):
        self.trace = browser == "build"
        options = ["-accel", accelerator, "-cpu", "host" if accelerator == "hvf" else "cortex-a72"]
        self.process = subprocess.Popen([
            "qemu-system-aarch64", "-machine", "virt-11.2,gic-version=3",
            *options, "-m", "2048" if browser else "512", "-smp", "2", "-display", "none", "-S", *extra,
            "-kernel", str(WORK / "boot/vmlinuz-virt"), "-initrd", str(WORK / ("browser-initramfs" if browser else "probe-initramfs")),
            "-append", "console=ttyAMA0 rdinit=/pinball-probe quiet" + (" pinball_build" if browser == "build" else ""),
            "-blockdev", f"driver=qcow2,node-name=disk,file.driver=file,file.filename={image}",
            "-device", "virtio-blk-device,drive=disk",
            "-qmp", f"unix:{directory}/qmp,server=on,wait=off",
            "-serial", f"unix:{directory}/serial,server=on,wait=off",
        ])
        stack.callback(self.stop)
        self.control = stack.enter_context(connect(directory / "qmp", self.process)).makefile("rwb")
        stack.callback(self.control.close)
        self.serial_socket = stack.enter_context(connect(directory / "serial", self.process))
        self.serial = self.serial_socket.makefile("rwb")
        stack.callback(self.serial.close)
        json.loads(self.control.readline())
        self.qmp("qmp_capabilities")

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def qmp(self, name, **args):
        self.control.write(json.dumps({"execute": name, "arguments": args}).encode() + b"\n")
        self.control.flush()
        while True:
            result = json.loads(self.control.readline())
            if "error" in result:
                raise RuntimeError(f"{name}: {result['error']}")
            if "return" in result:
                return result["return"]

    def snapshot(self, action, tag):
        self.qmp("stop")
        self.qmp("snapshot-" + action, **{"job-id": "snapshot", "tag": tag, "vmstate": "disk", "devices": ["disk"]})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            jobs = self.qmp("query-jobs")
            for job in jobs:
                if job["id"] == "snapshot" and job["status"] == "concluded":
                    self.qmp("job-dismiss", id="snapshot")
                    if "error" in job:
                        raise RuntimeError(job["error"])
                    return
            time.sleep(.025)
        raise TimeoutError(f"Snapshot {action} timed out")

    def command(self, text=None):
        if text is not None:
            self.serial.write(text.encode() + b"\n")
            self.serial.flush()
        while line := self.serial.readline():
            decoded = line.decode(errors="replace").strip()
            if self.trace:
                print(decoded, flush=True)
            if decoded.startswith("PROBE "):
                return decoded
        raise RuntimeError("Guest serial port closed")


@contextmanager
def vm(image, accelerator, **kwargs):
    with tempfile.TemporaryDirectory(prefix="pv-", dir="/tmp") as tmp, ExitStack() as stack:
        yield Vm(stack, Path(tmp), image, accelerator, **kwargs)


def clone(source, target):
    subprocess.run(["cp", "-c", source, target], check=True)


def expect(got, expected):
    if got != "PROBE " + expected:
        raise AssertionError(f"Expected {expected!r}, received {got!r}")


def restore(machine, tag):
    machine.snapshot("load", tag)
    machine.qmp("cont")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accelerator", choices=("hvf", "tcg"), default="hvf")
    args = parser.parse_args()
    guest()
    with tempfile.TemporaryDirectory(dir=WORK) as directory:
        paths = [Path(directory) / (name + ".qcow2") for name in ("parent", "left", "right", "child")]
        parent, left, right, child = paths
        checked("qemu-img", "create", "-f", "qcow2", parent, "32M")
        begin = time.monotonic()
        with vm(parent, args.accelerator, extra=("-nic", "none")) as machine:
            machine.qmp("cont")
            expect(machine.command(), "ready")
            ready = time.monotonic()
            machine.snapshot("save", "parent")
            saved = time.monotonic()
        print(f"boot={ready-begin:.3f}s save={saved-ready:.3f}s", flush=True)
        clone(parent, left)
        clone(parent, right)
        with vm(left, args.accelerator) as a, vm(right, args.accelerator) as b:
            tick = time.monotonic()
            restore(a, "parent")
            restore(b, "parent")
            expect(a.command("read"), "value original original")
            expect(b.command("read"), "value original original")
            print(f"restore_two={time.monotonic()-tick:.3f}s", flush=True)
            expect(a.command("write left"), "written")
            expect(b.command("write right"), "written")
            expect(a.command("read"), "value left left")
            expect(b.command("read"), "value right right")
            a.snapshot("save", "child")
        clone(left, child)
        with vm(child, args.accelerator) as a:
            restore(a, "child")
            expect(a.command("read"), "value left left")
        clone(parent, right)
        with vm(right, args.accelerator) as b:
            restore(b, "parent")
            expect(b.command("read"), "value original original")
        print(f"parent_allocated_bytes={parent.stat().st_blocks * 512} child_allocated_bytes={child.stat().st_blocks * 512}")
