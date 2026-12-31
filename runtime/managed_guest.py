"""Prepare a Pinball-managed Linux guest (ARM64 or x86_64) from an application bundle."""

import argparse
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import sys
import shutil
import subprocess
import tempfile
from urllib.request import Request, urlopen

RUNTIME = Path(__file__).resolve().parent
MANAGED = RUNTIME / "managed"

PROFILES = {
    ("Darwin", "arm64"): {
        "arch": "arm64",
        # Debian trixie-slim ARM64, pinned to the single layer of the official image.
        "debian_layer": "9ecb652be573c707bd41b8b97f2597c2edd52a5ca421b966f5c8fc8a118ba6ed",
        "alpine_arch": "aarch64",
        "qemu_bin": "qemu-system-aarch64",
        "machine_args": ["-machine", "virt-11.2,gic-version=3", "-accel", "hvf", "-cpu", "host"],
        "blk_device": "virtio-blk-device",
        "net_device": "virtio-net-device",
        "console": "ttyAMA0",
    },
    ("Linux", "x86_64"): {
        "arch": "x86_64",
        # Debian trixie-slim amd64, pinned to the single layer of the official image.
        "debian_layer": "95e67d9a68c49a4851abf3fb57c4ce47e2062edebb16dd0a4bd711b40f37a13b",
        "alpine_arch": "x86_64",
        "qemu_bin": "qemu-system-x86_64",
        "machine_args": ["-machine", "q35", "-accel", "kvm", "-cpu", "host", "-vga", "none"],
        "blk_device": "virtio-blk-pci",
        "net_device": "virtio-net-pci",
        "console": "ttyS0",
    },
}
ALPINE_RELEASE = "3.23.8"


def host_profile(system=None, machine=None):
    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    if machine == "aarch64":
        machine = "arm64"
    elif machine == "amd64":
        machine = "x86_64"
    try:
        return PROFILES[(system, machine)]
    except KeyError:
        raise RuntimeError(
            f"Managed Linux guests are not supported on {system} {machine} (supported: macOS arm64, Linux x86_64)"
        )


def default_cache(system=None):
    system = platform.system() if system is None else system
    if system == "Darwin":
        return Path.home() / "Library" / "Caches" / "pinball" / "managed-linux"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "pinball" / "managed-linux"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def debian_archive(cache, layer):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive = cache / f"debian-{layer}.tar.gz"
    with (cache / ".downloads.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if archive.exists() and sha256(archive) == layer:
            return archive

        with urlopen(
            "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/debian:pull", timeout=20
        ) as response:
            token = json.load(response)["token"]
        request = Request(
            f"https://registry-1.docker.io/v2/library/debian/blobs/sha256:{layer}",
            headers={"Authorization": f"Bearer {token}"},
        )
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            pending = Path(directory) / archive.name
            with urlopen(request, timeout=60) as response, pending.open("wb") as output:
                shutil.copyfileobj(response, output)
            if sha256(pending) != layer:
                raise RuntimeError("Debian root filesystem does not match the pinned digest")
            pending.replace(archive)
        return archive


def boot_files(cache, profile):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    boot = cache / f"boot-{profile['arch']}"
    kernel, initrd = boot / "vmlinuz-virt", boot / "initramfs-virt"
    with (cache / ".downloads.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if kernel.is_file() and initrd.is_file():
            return kernel, initrd
        if shutil.which("bsdtar") is None:
            raise RuntimeError(
                "bsdtar is required to extract the Alpine boot ISO (install libarchive-tools on Linux)"
            )
        alpine_arch = profile["alpine_arch"]
        iso = f"alpine-virt-{ALPINE_RELEASE}-{alpine_arch}.iso"
        url = f"https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/{alpine_arch}/{iso}"
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            stage = Path(directory)
            run("curl", "-fsSLO", url, "-O", url + ".sha256", cwd=stage)
            expected = (stage / (iso + ".sha256")).read_text().split()[0]
            if sha256(stage / iso) != expected:
                raise RuntimeError(f"Alpine boot ISO {iso} does not match its published SHA-256 checksum")
            run("bsdtar", "-xf", iso, "boot/vmlinuz-virt", "boot/initramfs-virt", cwd=stage)
            boot.mkdir(exist_ok=True)
            for target in (kernel, initrd):
                (stage / "boot" / target.name).replace(target)
        return kernel, initrd


def copy_disk(src, dst):
    if platform.system() == "Darwin":
        result = subprocess.run(["cp", "-c", str(src), str(dst)], stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            return
    elif shutil.which("cp") is not None:
        result = subprocess.run(["cp", "--reflink=auto", str(src), str(dst)], stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            return
    shutil.copyfile(src, dst)


def ensure_base_disk(cache, profile, kernel, initrd, base_packages):
    base_inputs = {
        "schema": 1,
        "arch": profile["arch"],
        "debian_layer": profile["debian_layer"],
        "kernel": sha256(kernel),
        "initrd": sha256(initrd),
        "init": sha256(MANAGED / "init"),
        "base_packages": list(base_packages),
    }
    base_key = hashlib.sha256(json.dumps(base_inputs, sort_keys=True).encode()).hexdigest()[:16]
    base_disk = cache / f"base-{base_key}.qcow2"
    base_meta = cache / f"base-{base_key}.json"
    with (cache / f"base-{base_key}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if base_disk.is_file() and base_meta.is_file():
            try:
                if json.loads(base_meta.read_text()) == base_inputs:
                    return base_disk
            except json.JSONDecodeError:
                pass
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            stage = Path(directory)
            shutil.copy2(MANAGED / "init", stage / "pinball-init")
            os.chmod(stage / "pinball-init", 0o755)
            shutil.copyfile(debian_archive(cache, profile["debian_layer"]), stage / "linux-root.tar.gz")
            (stage / "base-packages").write_text((" ".join(base_packages) + "\n") if base_packages else "")
            provision_initrd = stage / "base.initrd"
            write_initrd(initrd, provision_initrd, stage, ["pinball-init", "linux-root.tar.gz", "base-packages"])
            disk = stage / base_disk.name
            run("qemu-img", "create", "-f", "qcow2", disk, "4G")
            boot_log = cache / f"base-{base_key}.provision.log"
            console = profile["console"]
            with boot_log.open("wb") as log:
                run(
                    profile["qemu_bin"], *profile["machine_args"],
                    "-m", "3072", "-smp", "2", "-display", "none", "-serial", "stdio", "-no-reboot",
                    "-kernel", kernel, "-initrd", provision_initrd,
                    "-append", f"console={console} rdinit=/pinball-init panic=1 quiet pinball_provision_base",
                    "-drive", f"if=none,format=qcow2,file={disk},id=disk", "-device", f"{profile['blk_device']},drive=disk",
                    "-netdev", "user,id=net", "-device", f"{profile['net_device']},netdev=net",
                    timeout=600, stdout=log, stderr=subprocess.STDOUT,
                )
            serial = boot_log.read_text(errors="replace")
            if "PINBALL managed base provisioned" not in serial:
                tail = "\n".join(serial.splitlines()[-40:])
                raise RuntimeError(f"Base guest provisioning failed. See {boot_log}\n{tail}")
            meta_tmp = stage / base_meta.name
            meta_tmp.write_text(json.dumps(base_inputs, indent=2) + "\n")
            disk.replace(base_disk)
            meta_tmp.replace(base_meta)
        return base_disk


def write_initrd(base, destination, staging, paths):
    archive = run(
        "cpio", "-o", "-H", "newc", cwd=staging,
        input=("".join(f"{name}\n" for name in paths)).encode(),
        stdout=subprocess.PIPE,
    ).stdout
    destination.write_bytes(base.read_bytes() + gzip.compress(archive, mtime=0))


def read_helpers(root, entries):
    if not entries:
        return {}
    flags = os.O_RDONLY | os.O_NOFOLLOW
    from contextlib import ExitStack
    with ExitStack() as stack:
        directory = os.open(root, flags | os.O_DIRECTORY)
        stack.callback(os.close, directory)
        for part in ("pinball", "helpers"):
            directory = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            stack.callback(os.close, directory)
        files = {}
        for name, entry in entries.items():
            filename = entry["rel_path"]
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) or filename in ("", ".", "..") or "/" in filename:
                raise ValueError("Invalid helper registration")
            fd = os.open(filename, flags | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as source:
                mode = os.fstat(source.fileno()).st_mode
                if not stat.S_ISREG(mode) or not mode & 0o111:
                    raise ValueError("Helper must be an executable regular file")
                data = source.read()
            if hashlib.sha256(data).hexdigest() != entry["digest"]:
                raise ValueError("Helper changed during guest build")
            files[name] = data
        return files


def prepare_locked(payload, browser, output, cache, helpers, project_root):
    helper_files = read_helpers(project_root, helpers)
    profile = host_profile()
    if platform.system() == "Linux":
        kvm = Path("/dev/kvm")
        if not kvm.exists() or not os.access(kvm, os.R_OK | os.W_OK):
            raise RuntimeError("/dev/kvm is unavailable or not readable/writable by the current user")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    kernel, initrd = boot_files(cache, profile)
    browser_value = "" if browser in (None, "", "none") else browser
    inputs = {
        "arch": profile["arch"],
        "debian_layer": profile["debian_layer"],
        "payload": sha256(payload),
        "browser": browser_value,
        **{
            path.name: sha256(path)
            for path in [kernel, initrd, Path(__file__), RUNTIME / "guest-adapter.py", *MANAGED.iterdir()]
            if path.is_file()
        },
    }
    if helpers:
        inputs["helpers"] = helpers
    manifest = output / "guest.json"
    if manifest.exists() and all((output / name).is_file() for name in ("vmlinuz", "initrd", "root.qcow2")):
        try:
            current = json.loads(manifest.read_text())
        except json.JSONDecodeError:
            current = {}
        if current.get("schema") == 1 and current.get("inputs") == inputs and (not helpers or (output / "helper-token").is_file()):
            print(json.dumps(current))
            return

    base_packages = ["chromium"] if browser_value == "/usr/bin/chromium" else []
    base_disk = ensure_base_disk(cache, profile, kernel, initrd, base_packages)

    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        shutil.copy2(MANAGED / "init", stage / "pinball-init")
        os.chmod(stage / "pinball-init", 0o755)
        shutil.copy2(MANAGED / "cdp-relay.py", stage / "cdp-relay.py")
        shutil.copy2(RUNTIME / "guest-adapter.py", stage / "guest-adapter.py")
        shutil.copyfile(payload, stage / "app.tar")
        (stage / "browser-command").write_text((browser_value + "\n") if browser_value else "")
        prepared = stage / "prepared"
        prepared.mkdir()
        provision_initrd = stage / "provision.initrd"
        provision_paths = ["pinball-init", "app.tar", "cdp-relay.py", "guest-adapter.py", "browser-command"]
        if helpers:
            prepared.chmod(0o700)
            bundle = stage / "pinball-helpers"
            bundle.mkdir(mode=0o700)
            token = secrets.token_hex(32)
            for path in (stage / "helper-token", prepared / "helper-token"):
                with path.open("x") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(token)
            for name, data in helper_files.items():
                (bundle / name).write_bytes(data)
            provision_paths += ["helper-token", "pinball-helpers", *[f"pinball-helpers/{p.name}" for p in bundle.iterdir()]]
        write_initrd(initrd, provision_initrd, stage, provision_paths)
        disk = prepared / "root.qcow2"
        copy_disk(base_disk, disk)
        boot_log = output.with_suffix(".provision.log")
        console = profile["console"]
        with boot_log.open("wb") as log:
            run(
                profile["qemu_bin"], *profile["machine_args"],
                "-m", "3072", "-smp", "2", "-display", "none", "-serial", "stdio", "-no-reboot",
                "-kernel", kernel, "-initrd", provision_initrd,
                "-append", f"console={console} rdinit=/pinball-init panic=1 quiet pinball_provision_app",
                "-drive", f"if=none,format=qcow2,file={disk},id=disk", "-device", f"{profile['blk_device']},drive=disk",
                "-netdev", "user,id=net", "-device", f"{profile['net_device']},netdev=net",
                timeout=600, stdout=log, stderr=subprocess.STDOUT,
            )
        serial = boot_log.read_text(errors="replace")
        browser_version = None
        if browser_value:
            version = re.search(r"(?m)^Chromium (\d+\.\d+\.\d+\.\d+)", serial)
            if not version or "PINBALL managed guest provisioned" not in serial:
                tail = "\n".join(serial.splitlines()[-40:])
                raise RuntimeError(f"Guest provisioning failed. See {boot_log}\n{tail}")
            browser_version = version[1]
        elif "PINBALL managed guest provisioned" not in serial:
            tail = "\n".join(serial.splitlines()[-40:])
            raise RuntimeError(f"Guest provisioning failed. See {boot_log}\n{tail}")
        write_initrd(initrd, prepared / "initrd", stage, ["pinball-init"])
        shutil.copyfile(kernel, prepared / "vmlinuz")
        metadata = {
            "schema": 1,
            "arch": profile["arch"],
            "kernel_args": f"console={console} rdinit=/pinball-init quiet",
            "browser_version": browser_version,
            "inputs": inputs,
        }
        if helpers:
            metadata.update(helpers=inputs["helpers"], helper_port=931)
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


def prepare(payload, browser, output, cache=None, helpers=None, project_root=None):
    cache = default_cache() if cache is None else cache
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare_locked(payload, browser, output, cache, helpers, project_root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True, help="tar archive with provision and start scripts")
    parser.add_argument("--browser", default="/usr/bin/chromium", help="browser executable installed by provision, or 'none' for browserless guests")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=None, help="download cache directory for boot and base Linux files")
    parser.add_argument("--project-root", type=Path)
    args = parser.parse_args()
    cache = args.cache.resolve() if args.cache is not None else None
    helpers = json.load(sys.stdin) if args.project_root else None
    prepare(args.payload.resolve(strict=True), args.browser, args.output.resolve(), cache, helpers, args.project_root)


if __name__ == "__main__":
    main()
