"""Prepare a Pinball-managed ARM64 Linux guest from an application bundle."""

import argparse
import fcntl
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import Request, urlopen

RUNTIME = Path(__file__).resolve().parent
MANAGED = RUNTIME / "managed"


def default_cache():
    return Path.home() / "Library" / "Caches" / "pinball" / "managed-linux"
# Debian trixie-slim ARM64, pinned to the single layer of the official image.
DEBIAN_LAYER = "9ecb652be573c707bd41b8b97f2597c2edd52a5ca421b966f5c8fc8a118ba6ed"
ALPINE_RELEASE = "3.23.8"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def debian_archive(cache):
    archive = cache / f"debian-{DEBIAN_LAYER}.tar.gz"
    if archive.exists() and sha256(archive) == DEBIAN_LAYER:
        return archive

    with urlopen(
        "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/debian:pull", timeout=20
    ) as response:
        token = json.load(response)["token"]
    request = Request(
        f"https://registry-1.docker.io/v2/library/debian/blobs/sha256:{DEBIAN_LAYER}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        pending = Path(directory) / archive.name
        with urlopen(request, timeout=60) as response, pending.open("wb") as output:
            shutil.copyfileobj(response, output)
        if sha256(pending) != DEBIAN_LAYER:
            raise RuntimeError("Debian root filesystem does not match the pinned digest")
        pending.replace(archive)
    return archive


def boot_files(cache):
    boot = cache / "boot"
    kernel, initrd = boot / "vmlinuz-virt", boot / "initramfs-virt"
    if kernel.is_file() and initrd.is_file():
        return kernel, initrd
    iso = f"alpine-virt-{ALPINE_RELEASE}-aarch64.iso"
    url = f"https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/aarch64/{iso}"
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        stage = Path(directory)
        run("curl", "-fsSLO", url, "-O", url + ".sha256", cwd=stage)
        run("shasum", "-a", "256", "-c", iso + ".sha256", cwd=stage)
        run("bsdtar", "-xf", iso, "boot/vmlinuz-virt", "boot/initramfs-virt", cwd=stage)
        boot.mkdir(exist_ok=True)
        for target in (kernel, initrd):
            (stage / "boot" / target.name).replace(target)
    return kernel, initrd


def write_initrd(base, destination, staging, paths):
    archive = run(
        "cpio", "-o", "-H", "newc", cwd=staging,
        input=("".join(f"{name}\n" for name in paths)).encode(),
        stdout=subprocess.PIPE,
    ).stdout
    destination.write_bytes(base.read_bytes() + gzip.compress(archive, mtime=0))


def prepare_locked(payload, browser, output, cache):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    kernel, initrd = boot_files(cache)
    inputs = {
        "debian_layer": DEBIAN_LAYER,
        "payload": sha256(payload),
        "browser": browser,
        **{path.name: sha256(path) for path in [kernel, initrd, Path(__file__), *MANAGED.iterdir()] if path.is_file()},
    }
    manifest = output / "guest.json"
    if manifest.exists() and all((output / name).is_file() for name in ("vmlinuz", "initrd", "root.qcow2")):
        try:
            current = json.loads(manifest.read_text())
        except json.JSONDecodeError:
            current = {}
        if current.get("schema") == 1 and current.get("inputs") == inputs:
            print(json.dumps(current))
            return

    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        shutil.copy2(MANAGED / "init", stage / "pinball-init")
        shutil.copy2(MANAGED / "cdp-relay.py", stage / "cdp-relay.py")
        shutil.copyfile(debian_archive(cache), stage / "linux-root.tar.gz")
        shutil.copyfile(payload, stage / "app.tar")
        (stage / "browser-command").write_text(browser + "\n")
        prepared = stage / "prepared"
        prepared.mkdir()
        provision_initrd = stage / "provision.initrd"
        write_initrd(initrd, provision_initrd, stage,
                     ["pinball-init", "linux-root.tar.gz", "app.tar", "cdp-relay.py", "browser-command"])
        disk = prepared / "root.qcow2"
        run("qemu-img", "create", "-f", "qcow2", disk, "4G")
        boot_log = output.with_suffix(".provision.log")
        with boot_log.open("wb") as log:
            run(
                "qemu-system-aarch64", "-machine", "virt-11.2,gic-version=3", "-accel", "hvf", "-cpu", "host",
                "-m", "3072", "-smp", "2", "-display", "none", "-serial", "stdio", "-no-reboot",
                "-kernel", kernel, "-initrd", provision_initrd,
                "-append", "console=ttyAMA0 rdinit=/pinball-init panic=1 quiet pinball_provision",
                "-drive", f"if=none,format=qcow2,file={disk},id=disk", "-device", "virtio-blk-device,drive=disk",
                "-netdev", "user,id=net", "-device", "virtio-net-device,netdev=net",
                timeout=600, stdout=log, stderr=subprocess.STDOUT,
            )
        serial = boot_log.read_text(errors="replace")
        version = re.search(r"(?m)^Chromium (\d+\.\d+\.\d+\.\d+)", serial)
        if not version or "PINBALL managed guest provisioned" not in serial:
            raise RuntimeError(f"Guest provisioning failed. See {boot_log}")
        write_initrd(initrd, prepared / "initrd", stage, ["pinball-init"])
        shutil.copyfile(kernel, prepared / "vmlinuz")
        metadata = {"schema": 1, "browser_version": version[1], "inputs": inputs}
        (prepared / "guest.json").write_text(json.dumps(metadata, indent=2) + "\n")
        previous = stage / "previous"
        if output.exists():
            output.rename(previous)
        try:
            prepared.rename(output)
        except OSError:
            if previous.exists():
                previous.rename(output)
            raise
        print(json.dumps(metadata))


def prepare(payload, browser, output, cache=None):
    cache = default_cache() if cache is None else cache
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare_locked(payload, browser, output, cache)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True, help="tar archive with provision and start scripts")
    parser.add_argument("--browser", default="/usr/bin/chromium", help="browser executable installed by provision")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=None, help="download cache directory for boot and base Linux files")
    args = parser.parse_args()
    cache = args.cache.resolve() if args.cache is not None else None
    prepare(args.payload.resolve(strict=True), args.browser, args.output.resolve(), cache)


if __name__ == "__main__":
    main()
