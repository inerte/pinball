"""Test persisted iOS simulator branch state on a single host."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import tempfile
import time
import uuid

BUNDLE = "org.pinball.branch-probe"
DEVICE = "com.apple.CoreSimulator.SimDeviceType.iPhone-16e"


def command(*args, timeout=180):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def sim(*args):
    return command("xcrun", "simctl", *args)


def build(directory):
    app = directory / "Probe.app"
    app.mkdir()
    with (app / "Info.plist").open("wb") as out:
        plistlib.dump({
            "CFBundleIdentifier": BUNDLE,
            "CFBundleExecutable": "Probe",
            "CFBundleName": "Pinball Branch Probe",
            "CFBundlePackageType": "APPL",
            "CFBundleVersion": "1",
            "CFBundleShortVersionString": "1.0",
            "CFBundleSupportedPlatforms": ["iPhoneSimulator"],
            "MinimumOSVersion": "17.4",
            "UILaunchScreen": {},
        }, out)
    sdk = command("xcrun", "--sdk", "iphonesimulator", "--show-sdk-path")
    entitlements = directory / "entitlements.plist"
    application_identifier = f"PINBALLDEV.{BUNDLE}"
    with entitlements.open("wb") as out:
        plistlib.dump({
            "application-identifier": application_identifier,
            "keychain-access-groups": [application_identifier],
        }, out)
    command("xcrun", "--sdk", "iphonesimulator", "swiftc", "-parse-as-library",
            "-sdk", sdk, "-target", f"{platform.machine()}-apple-ios17.4-simulator",
            "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT",
            "-Xlinker", "__entitlements", "-Xlinker", str(entitlements),
            str(Path(__file__).with_name("Probe.swift")), "-o", str(app / "Probe"))
    command("codesign", "--force", "--sign", "-", "--identifier", BUNDLE, str(app))
    return app


def delete(device):
    try:
        sim("delete", device)
    except (subprocess.SubprocessError, OSError) as error:
        print(f"Could not delete probe simulator {device}: {error}", flush=True)


def boot(device):
    sim("bootstatus", device, "-b")


def physical_container(device, reported):
    # CoreSimulator can report the ancestor's absolute path for a cloned app.
    parts = list(reported.parts)
    parts[parts.index("Devices") + 1] = device
    local = Path(*parts)
    if not local.is_dir():
        raise RuntimeError(f"Physical app container missing for {device}: {local}")
    return local


def ask(device, operation, *values):
    nonce = uuid.uuid4().hex
    deadline = time.monotonic() + 150
    while True:
        try:
            reported = Path(sim("get_app_container", device, BUNDLE, "data"))
            local = physical_container(device, reported)
            env = dict(os.environ, SIMCTL_CHILD_PINBALL_PROBE_OUTBOX=str(local / "Library" / "Application Support"))
            subprocess.run(
                ["xcrun", "simctl", "launch", "--terminate-running-process",
                 device, BUNDLE, operation, nonce, *values],
                env=env, check=True, timeout=45, stdout=subprocess.DEVNULL,
            )
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for container in (local, reported):
            result = container / "tmp" / f"result-{nonce}.json"
            if result.exists():
                response = json.loads(result.read_text())
                outbox = Path(response.pop("outboxPath"))
                response["outboxInDeviceContainer"] = outbox.resolve().is_relative_to(local.resolve())
                return response
        time.sleep(0.1)
    raise TimeoutError(f"No {operation} result from simulator {device}")


def run(directory, stack, report):
    def provision(name, parent=None):
        start = time.monotonic()
        label = f"Pinball Probe {name} {tag}"
        device = sim("clone", parent, label) if parent else sim("create", label, DEVICE, runtime)
        stack.callback(delete, device)
        report(f"{name} {'clone' if parent else 'create'}: {time.monotonic() - start:.1f}s")
        return device

    def check(label, device, operation, expected, *values):
        start = time.monotonic()
        result = ask(device, operation, *values)
        passed = (
            result.get("session") == f"{expected}-session"
            and result.get("outbox") == f"{expected}-outbox"
            and result.get("readStatus") == 0
            and result.get("outboxInDeviceContainer") is True
            and (operation != "write" or result.get("writeStatus") == 0)
            and "error" not in result
        )
        report(f"{'PASS' if passed else 'FAIL'} {label} ({time.monotonic() - start:.1f}s): {result}")
        if not passed:
            failures.append(label)
        return passed

    def write(label, device, value):
        return check(label, device, "write", value, f"{value}-session", f"{value}-outbox")

    def boot_timed(label, device):
        start = time.monotonic()
        boot(device)
        report(f"{label} boot: {time.monotonic() - start:.1f}s")

    failures = []
    tag = uuid.uuid4().hex[:8]
    runtimes = json.loads(sim("list", "runtimes", "-j"))["runtimes"]
    candidates = [
        entry for entry in runtimes
        if entry["isAvailable"]
        and entry["identifier"].startswith("com.apple.CoreSimulator.SimRuntime.iOS-")
        and any(item["identifier"] == DEVICE for item in entry["supportedDeviceTypes"])
    ]
    if not candidates:
        raise RuntimeError("No installed iOS runtime supports the iPhone 16e")
    runtime = max(candidates, key=lambda entry: tuple(map(int, entry["version"].split("."))))["identifier"]
    report(f"{command('xcodebuild', '-version').replace(chr(10), ', ')} / {runtime} / {platform.machine()}")
    app = build(directory)
    start = time.monotonic()
    root = provision("root")
    boot_timed("root", root)
    sim("install", root, str(app))
    if not write("root seed", root, "root"):
        raise RuntimeError("Control failed while seeding the root")
    report(f"Fresh simulator setup through seed: {time.monotonic() - start:.1f}s")
    sim("shutdown", root)
    boot_timed("root control", root)
    if not check("root after reboot", root, "read", "root"):
        raise RuntimeError("Control failed before cloning")
    sim("shutdown", root)

    a = provision("A", root)
    b = provision("B", root)
    with ThreadPoolExecutor(max_workers=2) as pool:
        boots = [pool.submit(boot_timed, label, device) for label, device in (("A", a), ("B", b))]
        for future in boots:
            future.result()
    check("A inherited root", a, "read", "root")
    check("B inherited root", b, "read", "root")
    write("A mutation", a, "a")
    write("B mutation", b, "b")
    check("A after both mutations", a, "read", "a")
    check("B after both mutations", b, "read", "b")
    sim("shutdown", a)
    sim("shutdown", b)

    a1 = provision("A1", a)
    boot_timed("A1", a1)
    check("A1 inherited A", a1, "read", "a")
    write("A1 mutation", a1, "a1")
    check("A1 after relaunch", a1, "read", "a1")
    sim("shutdown", a1)
    for label, device, value in (("A", a, "a"), ("B", b, "b"), ("root", root, "root")):
        boot_timed(label, device)
        check(f"{label} after A1 mutation", device, "read", value)
        sim("shutdown", device)
    if failures:
        raise AssertionError("Persistence checks failed: " + ", ".join(failures))


def main():
    lines = []

    def report(line):
        print(line, flush=True)
        lines.append(line)

    try:
        with tempfile.TemporaryDirectory(prefix="pinball-ios-") as directory, ExitStack() as stack:
            run(Path(directory), stack, report)
    except Exception as error:
        report(f"{type(error).__name__}: {error}")
        raise
    finally:
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as out:
                out.write("## iOS Simulator branching probe\n\n")
                out.write("\n".join(f"- {line}" for line in lines) + "\n")


if __name__ == "__main__":
    main()
