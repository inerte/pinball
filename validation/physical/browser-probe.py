"""Exercise browser, application, and disk continuity in QEMU clones."""
from contextlib import ExitStack
import gzip
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request

from probe import HERE, ROOT, WORK, VERSION, checked, clone, expect, guest, restore, vm


def image(branching=False):
    guest()
    name = f"alpine-minirootfs-{VERSION}-aarch64.tar.gz"
    base = "https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/aarch64"
    for asset in (name, name + ".sha256"):
        if not (WORK / asset).is_file():
            checked("curl", "-fsSLo", asset, f"{base}/{asset}", cwd=WORK)
    checked("shasum", "-a", "256", "-c", name + ".sha256", cwd=WORK)
    for source, dest in (("browser-init", "pinball-probe"), ("browser-app.py", "browser-app.py")):
        shutil.copyfile(HERE / source, WORK / dest)
    (WORK / "pinball-probe").chmod(0o755)
    shutil.copyfile(WORK / name, WORK / "alpine-root.tgz")
    inputs = b"pinball-probe\nbrowser-app.py\nalpine-root.tgz\n"
    if branching:
        shutil.copyfile(ROOT / "examples/branching/app.mjs", WORK / "branching-app.mjs")
        shutil.copyfile(HERE / "cdp-relay.py", WORK / "cdp-relay.py")
        shutil.copyfile(ROOT / "runtime/guest-adapter.py", WORK / "guest-adapter.py")
        inputs += b"branching-app.mjs\ncdp-relay.py\nguest-adapter.py\n"
    archive = checked("cpio", "-o", "-H", "newc", cwd=WORK,
                      input=inputs, stdout=subprocess.PIPE).stdout
    (WORK / "browser-initramfs").write_bytes((WORK / "boot/initramfs-virt").read_bytes() + gzip.compress(archive))
    completed = WORK / ("branching-root.qcow2" if branching else "browser-root.qcow2")
    if completed.exists():
        return completed
    with tempfile.TemporaryDirectory(dir=WORK) as directory:
        staging = Path(directory) / "root.qcow2"
        checked("qemu-img", "create", "-f", "qcow2", staging, "3G")
        with vm(staging, "hvf", browser="build", extra=("-netdev", "user,id=net", "-device", "virtio-net-device,netdev=net")) as machine:
            machine.serial_socket.settimeout(300)
            machine.qmp("cont")
            expect(machine.command(), "built")
        staging.rename(completed)
    return completed


def endpoint():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    return port, ("-netdev", f"user,id=net,restrict=on,hostfwd=tcp:127.0.0.1:{port}-10.0.2.15:9223", "-device", "virtio-net-device,netdev=net")


def browser(port, command, value=""):
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 25
    while True:
        try:
            with urllib.request.urlopen(url + "/json/version", timeout=1) as response:
                if response.status == 200:
                    break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)
    result = checked("node", HERE / "browser-client.mjs", url, command, value, cwd=ROOT, stdout=subprocess.PIPE)
    if result.stdout:
        return json.loads(result.stdout)


if __name__ == "__main__":
    import sys
    base = image(branching="--branching" in sys.argv)
    if "--prepare" in sys.argv:
        print(base)
        sys.exit(0)
    with tempfile.TemporaryDirectory(dir=WORK) as directory:
        parent, left, right, child = (Path(directory) / (name + ".qcow2") for name in ("parent", "left", "right", "child"))
        clone(base, parent)
        port, networking = endpoint()
        begin = time.monotonic()
        with vm(parent, "hvf", extra=networking, browser=True) as original:
            original.qmp("cont")
            expect(original.command(), "started")
            baseline = browser(port, "seed")
            ready = time.monotonic()
            original.snapshot("save", "parent")
            saved = time.monotonic()
        print(f"browser_ready={ready-begin:.3f}s save={saved-ready:.3f}s", flush=True)
        clone(parent, left)
        clone(parent, right)
        with ExitStack() as stack:
            clones = []
            clone_started = time.monotonic()
            for path in (left, right):
                port, networking = endpoint()
                machine = stack.enter_context(vm(path, "hvf", extra=networking, browser=True))
                restore(machine, "parent")
                clones.append((machine, port))
            ready = time.monotonic()
            for _, port in clones:
                assert browser(port, "read") == baseline
            print(f"two_clone_first_interaction={time.monotonic()-clone_started:.3f}s "
                  f"post_resume_browser_checks={time.monotonic()-ready:.3f}s", flush=True)
            rss = subprocess.check_output(["ps", "-o", "rss=", "-p",
                ",".join(str(machine.process.pid) for machine, _ in clones)], text=True)
            print(f"two_clone_sampled_rss_kib={sum(map(int, rss.split()))}", flush=True)
            for (_, port), value in zip(clones, ("left", "right")):
                browser(port, "write", value)
            for (_, port), value in zip(clones, ("left", "right")):
                state = browser(port, "read")
                assert state["app"] == {"memory": value, "disk": value, "pid": baseline["app"]["pid"]}, state
                assert state["heap"] == baseline["heap"] and state["text"] == value, state
            child_started = time.monotonic()
            clones[0][0].snapshot("save", "child")
            print(f"child_save={time.monotonic()-child_started:.3f}s "
                  f"parent_allocated_bytes={parent.stat().st_blocks * 512}", flush=True)
        clone(left, child)
        for path, tag, value in ((child, "child", "left"), (parent, "parent", "original")):
            copy = Path(directory) / f"check-{tag}.qcow2"
            clone(path, copy)
            port, networking = endpoint()
            with vm(copy, "hvf", extra=networking, browser=True) as machine:
                restore(machine, tag)
                state = browser(port, "read")
                assert state["app"]["disk"] == value and state["heap"] == baseline["heap"], state
        print("Verified Chromium heap, DOM, cookie, storage, application RAM, SQLite, and child restoration")
