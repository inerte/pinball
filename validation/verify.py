"""Validate public CLI paths, isolated negative inputs, and packaged adoption."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--binary", type=Path, default=ROOT / "target/debug/pinball")
BIN = parser.parse_args().binary.resolve()
NEGATIVE = ROOT / "validation/negative"


def run(root, *args, code=0, env=None):
    result = subprocess.run(
        [BIN, *args, "--root", str(root)],
        capture_output=True, text=True, env=os.environ | (env or {}),
    )
    assert result.returncode == code, (args, result.returncode, result.stdout, result.stderr)
    return result.stdout + result.stderr


def results(output):
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


banking = ROOT / "examples/banking"
tasks = ROOT / "examples/tasks"
assert "missing.pinball" in run(tasks, "check", "--json", "tests/missing.pinball", code=2)
assert "unknown semantic ID" in run(tasks, "run", "--affected", "typo-id", code=2)
assert "missing value" in run(tasks, "run", "--affected", code=2)
assert "unexpected argument" in run(tasks, "check", "tests", "extra", code=2)
missing = subprocess.run([BIN, "check", "--root", tasks, "tests/missing.pinball"], capture_output=True, text=True)
assert missing.returncode == 2 and "missing.pinball" in missing.stderr
branching = ROOT / "examples/branching"
graph = json.loads(run(branching, "branch", "graph", "--json"))
memory = next(branch for branch in graph if branch["name"] == "Memory created")
assert memory["ancestors"] == ["Synthetic account exists", "Onboarding pending"]
assert "Seeded chat" in run(branching, "explain", "--affected", "onboarded")
assert "Edit a memory" not in run(branching, "explain", "--affected", "onboarded").split('"tests":', 1)[1]
for attempt in range(2):
    replay = results(subprocess.check_output(
        [BIN, "run", "--root", branching, "--json", "--", "--workers=2"],
        text=True,
    ))
    passed = [test for test in replay if test.get("type") == "test" and test.get("status") == "passed"]
    assert len(passed) == 6 and all("Replay branch" in json.dumps(test["steps"]) for test in passed)
backend = results(run(tasks, "run", "--json", env={"PLAYWRIGHT_BROWSERS_PATH": "/nonexistent-pinball-browsers"}))
assert sum(event.get("status") == "passed" and event["type"] == "test" for event in backend) == 2
bank = results(run(banking, "run", "--json"))
assert {item["environment"] for item in bank if item.get("title") == "Transfer $25"} == {
    "chromium-light-desktop-chrome",
    "chromium-dark-desktop-chrome",
    "firefox-light-desktop-chrome",
    "firefox-dark-desktop-chrome",
}
assert len([event for event in bank if event["type"] == "test"]) == 5
defect = run(banking, "run", "--unsafe-artifacts", code=1, env={"BANKING_DEFECT": "1"})
for text in ("display-balance", "Expected equals 7500", 'Observed "$74.00"', "tests/transfer.pinball:", "semantics/banking.toml:", "trace.zip", ".png"):
    assert text in defect, defect

with tempfile.TemporaryDirectory(prefix="pinball-validation-") as scratch:
    scratch = Path(scratch)
    mismatch = scratch / "actor.pinball"
    mismatch.write_text('test "Wrong sender"\nsetup\n  Alice has a balance of $100\n  Bob has a balance of $0\n  Alice is signed in\ndo Alice opens the application\ndo Alice opens Transfer\ndo Bob sends $25 to Alice\n')
    rejected = results(run(banking, "run", str(mismatch), "--json", code=1))[0]
    assert "authenticated" in rejected["errors"][0], rejected
    assert "browser.fill" not in json.dumps(rejected["steps"])
    branched = scratch / "branching"
    shutil.copytree(branching, branched, ignore=shutil.ignore_patterns(".pinball", "node_modules"))
    branches = branched / "branches" / "account.pinball"
    original = branches.read_text()
    for change, diagnostic in (
        (original.replace('from "Synthetic account exists"', 'from "Missing"', 1), "unknown parent"),
        (original.replace('from "Synthetic account exists"', 'from "Memory created"', 1), "cyclic branch"),
        (original + '\nbranch "Memory created"\ndo I sign in\n', "duplicate branch"),
        (original.replace('branch "Onboarding pending"\nfrom "Synthetic account exists"',
                          'branch "Onboarding pending"\nfrom "Synthetic account exists"\n'
                          'matrix\n  browser\n    Firefox', 1).replace('branch "Memory created"\nfrom "Onboarding pending"',
                          'branch "Memory created"\nfrom "Onboarding pending"\n'
                          'matrix\n  browser\n    Chromium', 1), "incompatible browser matrix"),
    ):
        branches.write_text(change)
        assert diagnostic in run(branched, "check", code=2)

    branches.write_text(original)
    (branched / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    (branched / "semantics" / "navigation.toml").write_text("""
[[operation]]
id = "unsafe-port-navigation"
kind = "action"
phrase = "Navigate to the unavailable page"
steps = [{ op = "browser.goto", path = "http://127.0.0.1:1/example?token=remove-me#hidden" }]
""")
    (branched / "tests" / "navigation.pinball").write_text(
        'test "Navigation diagnostics"\ndo Navigate to the unavailable page\n')
    failed_navigation = run(branched, "run", "tests/navigation.pinball", "--json", code=1)
    assert "ERR_UNSAFE_PORT" in failed_navigation and "browser.goto failed" in failed_navigation
    assert "remove-me" not in failed_navigation and "#hidden" not in failed_navigation

    app_file = branched / "app.mjs"
    app_file.write_text(app_file.read_text().replace(
        "return send(200, '<h1>' + (account.onboarded ? 'Memory' : 'Onboarding') + '</h1>'",
        "return send(200, '<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>Memory</title><h1>' + (account.onboarded ? 'Memory' : 'Onboarding') + '</h1>'",
    ))
    (branched / "semantics" / "browser-reads.toml").write_text("""
[[operation]]
id = "title-is-memory"
kind = "observation"
phrase = "The page title is Memory"
read = { op = "browser.title" }
compare = { equals = "Memory" }

[[operation]]
id = "path-is-memory"
kind = "observation"
phrase = "The page path is /memory"
read = { op = "browser.url", part = "pathname" }
compare = { equals = "/memory" }

[[operation]]
id = "url-contains-memory"
kind = "observation"
phrase = "The full URL contains /memory"
read = { op = "browser.url" }
compare = { contains = "/memory" }

[[operation]]
id = "input-has-original"
kind = "observation"
phrase = "The memory input has Original memory"
read = { op = "browser.value", locator = { label = "Memory text" } }
compare = { equals = "Original memory" }
""")
    (branched / "tests" / "browser-reads.pinball").write_text("""test "Browser observation primitives"
from "Memory created"
expect
  The page title is Memory
  The page path is /memory
  The full URL contains /memory
  The memory input has Original memory
""")
    reads_result = results(run(branched, "run", "tests/browser-reads.pinball", "--json"))
    assert any(event.get("type") == "test" and event.get("status") == "passed" for event in reads_result), reads_result

    # Ensure src/devices.rs stays in sync with @playwright/test built-in devices.
    import re
    rust_devices = set(re.findall(r'^    (".*"),$', (ROOT / "src/devices.rs").read_text(), re.MULTILINE))
    rust_devices = {json.loads(item) for item in rust_devices}
    pw_devices = set(json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", "import { devices } from '@playwright/test'; console.log(JSON.stringify(Object.keys(devices)));"],
        cwd=ROOT, text=True,
    )))
    assert rust_devices == pw_devices, (len(rust_devices), len(pw_devices), rust_devices ^ pw_devices)

    pinball_toml = branched / "pinball.toml"
    original_toml = pinball_toml.read_text()
    pinball_toml.write_text('[environment]\nprovider = "replay"\n')
    missing_device = scratch / "missing-device.pinball"
    missing_device.write_text('test "Missing device"\ndo Navigate to the unavailable page\n')
    assert "browser scenario requires a device matrix" in run(branched, "check", str(missing_device), code=2)
    pinball_toml.write_text('[environment]\nprovider = "replay"\n[matrix]\ndevice = ["iPhone 999"]\n')
    assert "unknown Playwright device" in run(branched, "check", str(missing_device), code=2)
    pinball_toml.write_text(original_toml)
    bad_device = scratch / "bad-device.pinball"
    bad_device.write_text('test "Unknown device"\nmatrix\n  device\n    "iPhone 999"\nexpect The memory input has Original memory\n')
    assert "unknown Playwright device" in run(branched, "check", str(bad_device), code=2)
    unquoted_device = scratch / "unquoted-device.pinball"
    unquoted_device.write_text('test "Unquoted device"\nmatrix\n  device\n    iPhone 15\nexpect The memory input has Original memory\n')
    assert "quoted Playwright device" in run(branched, "check", str(unquoted_device), code=2)
    backend_device = scratch / "backend-device.pinball"
    backend_device.write_text('test "Backend device"\nmatrix\n  device\n    "iPhone 15"\nexpect The task export exists\n')
    assert "device matrix requires browser operations" in run(tasks, "check", str(backend_device), code=2)
    branches.write_text(original.replace(
        'branch "Onboarding pending"\nfrom "Synthetic account exists"',
        'branch "Onboarding pending"\nfrom "Synthetic account exists"\nmatrix\n  device\n    "Desktop Chrome"', 1
    ).replace(
        'branch "Memory created"\nfrom "Onboarding pending"',
        'branch "Memory created"\nfrom "Onboarding pending"\nmatrix\n  device\n    "iPhone 15"', 1
    ))
    assert "incompatible device matrix" in run(branched, "check", code=2)
    branches.write_text(original)

    app_file.write_text(app_file.read_text().replace(
        '<p data-testid="memory">',
        '<p data-testid="viewport-width"></p><script>document.querySelector(\\\'[data-testid="viewport-width"]\\\').textContent = String(window.innerWidth);</script><p data-testid="memory">',
    ))
    (branched / "semantics" / "devices.toml").write_text("""
[[operation]]
id = "viewport-width"
kind = "observation"
phrase = "The viewport width is {width}"
params = { width = "string" }
read = { op = "browser.text", locator = { testid = "viewport-width" } }
compare = { equals = "{width}", timeout = 5000 }
""")
    (branched / "tests" / "devices.pinball").write_text("""test "Responsive matrix"
from "Memory created"
matrix
  browser
    Chromium
    Firefox
  device
    "Desktop Chrome"
    "iPhone 15"
expect The page title is Memory

test "Desktop width"
from "Memory created"
matrix
  device
    "Desktop Chrome"
expect The viewport width is 1280

test "Mobile width"
from "Memory created"
matrix
  device
    "iPhone 15"
expect The viewport width is 393
""")
    device_events = results(run(branched, "run", "tests/devices.pinball", "--json"))
    device_tests = [event for event in device_events if event.get("type") == "test"]
    assert all(event["status"] == "passed" for event in device_tests), device_tests
    assert {event["environment"] for event in device_tests if event["title"] == "Responsive matrix"} == {
        "chromium-light-desktop-chrome",
        "chromium-light-iphone-15",
        "firefox-light-desktop-chrome",
        "firefox-light-iphone-15",
    }, device_tests
    assert len(device_tests) == 6, device_tests

    # Cache management must work without dispatching commands to the installed runtime.
    older = scratch / "older-provider"
    older.mkdir()
    (older / "pinball.toml").write_text('[environment.qemu]\ncache = "./cache"\nmax_cache_gib = 3\n')
    empty = json.loads(run(older, "cache", "stats", "--json"))
    assert empty["quota_bytes"] == 3 * 1024**3 and empty["snapshot_count"] == 0
    assert json.loads(run(older, "cache", "list", "--json")) == []
    import time
    older_pinball = older / ".pinball"
    older_pinball.mkdir(exist_ok=True)
    (older_pinball / "managed-environment").mkdir()
    now = time.time()
    for i in range(1, 8):
        entry = older_pinball / f"run-000000000000000{i}"
        entry.mkdir()
        manifest = entry / "manifest.json"
        manifest.write_text("{}")
        ts = now - (8 - i) * 60
        os.utime(manifest, (ts, ts))
    pruned = json.loads(run(older, "cache", "prune", "--json"))
    assert pruned["compiled_removed"] == ["run-0000000000000001", "run-0000000000000002"], pruned
    assert (older_pinball / "managed-environment").is_dir()
    assert sorted(p.name for p in older_pinball.glob("run-*")) == [f"run-000000000000000{i}" for i in range(3, 8)]
    cleared = json.loads(run(older, "cache", "clear", "--json"))
    assert cleared["compiled_removed"] == [f"run-000000000000000{i}" for i in range(3, 8)], cleared
    assert list(older_pinball.glob("run-*")) == []
    assert (older_pinball / "managed-environment").is_dir()

    copy = scratch / "tasks"
    shutil.copytree(tasks, copy, ignore=shutil.ignore_patterns(".pinball", "node_modules", "test-results"))
    (copy / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    for name, expected in (("unknown", "unknown semantic phrase"), ("invalid", "invalid parameter")):
        scenario = copy / "tests" / (name + ".pinball")
        shutil.copyfile(NEGATIVE / scenario.name, scenario)
        assert expected in run(copy, "check", f"tests/{scenario.name}", code=2)
        scenario.unlink()
    for name, expected in (("ambiguous", "ambiguous phrase"), ("circular", "circular dependency"), ("capability", "capability violation")):
        definition = copy / "semantics" / (name + ".toml")
        shutil.copyfile(NEGATIVE / definition.name, definition)
        assert expected in run(copy, "check", code=2)
        definition.unlink()
    shutil.copyfile(NEGATIVE / "multiple.pinball", copy / "tests/multiple.pinball")
    failures = results(run(copy, "run", "tests/multiple.pinball", "--json", code=1))
    failed_test = next(event for event in failures if event["type"] == "test")
    assert all(name in failed_test["errors"][0] for name in ("export-exists", "export-contains"))
    assert len(failed_test["steps"]) == 1
    assert "Archive a task" in run(tasks, "explain", "--affected", "archive")
    assert "Export completed task" not in run(tasks, "explain", "--affected", "archive")

    run(copy, "compile", "tests/export.pinball")
    compiled = copy / ".pinball/compiled"
    first = {file.name: file.read_bytes() for file in compiled.iterdir()}
    (compiled / "manifest.json").unlink()
    run(copy, "compile", "tests/export.pinball")
    assert first == {file.name: file.read_bytes() for file in compiled.iterdir()}
    source_map = json.loads((compiled / "source-map.json").read_text())
    assert source_map["case-0.spec.ts"][0]["behavior"]["file"] == "tests/export.pinball"
    assert source_map["case-0.spec.ts"][0]["definition"]["file"] == "semantics/tasks.toml"

    # The warm run must recompile if a semantic definition changes.
    run(copy, "run", "tests/export.pinball")
    definitions = copy / "semantics/tasks.toml"
    before = definitions.read_text()
    definitions.write_text(before.replace('field = "/done"','field = "/missing"'))
    assert "JSON field is missing" in run(copy, "run", "tests/export.pinball", code=1)
    definitions.write_text(before)
    run(copy, "run", "tests/export.pinball")
    non_qemu_prune = json.loads(run(copy, "cache", "prune", "--json"))
    assert non_qemu_prune["removed"] == [] and isinstance(non_qemu_prune["compiled_removed"], list), non_qemu_prune

    subprocess.check_output(["pnpm", "pack", "--pack-destination", str(scratch)], cwd=ROOT / "runtime", text=True)
    archive = next(scratch.glob("*.tgz"))
    import tarfile
    with tarfile.open(archive, "r:gz") as bundle:
        members = {member.name: member for member in bundle.getmembers()}
    for required in ("package/managed_guest.py", "package/managed/init", "package/managed/cdp-relay.py"):
        assert required in members, f"missing {required} in packaged runtime"
    assert members["package/managed/init"].mode & 0o111, "managed/init must be executable"
    host = scratch / "host"
    host.mkdir()
    run(host, "init", "--runtime", str(archive))
    subprocess.run(["pnpm", "install"], cwd=host, check=True, capture_output=True)
    assert "pinball guest build" in run(host, "guest", code=2)
    assert "--payload" in run(host, "guest", "build", code=2)
    dummy_payload = scratch / "app.tar"
    dummy_payload.write_bytes(b"")
    assert "managed_image" in run(host, "guest", "build", "--payload", str(dummy_payload), code=2)
    resolved_guest = subprocess.check_output(
        ["node", "--input-type=module", "-e",
         "import {fileURLToPath} from 'node:url'; console.log(fileURLToPath(new URL('./managed_guest.py', import.meta.resolve('pinball-runtime'))))"],
        cwd=host, text=True,
    ).strip()
    assert Path(resolved_guest).is_file(), resolved_guest
    cache_dir = subprocess.check_output(
        ["python3", "-c",
         "import importlib.util, sys; s = importlib.util.spec_from_file_location('mg', sys.argv[1]); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.default_cache())",
         resolved_guest],
        text=True,
    ).strip()
    assert (
        cache_dir.endswith("Library/Caches/pinball/managed-linux")
        or cache_dir.endswith(".cache/pinball/managed-linux")
        or cache_dir.endswith("/pinball/managed-linux")
    ), cache_dir
    (host / "semantics/new.toml").write_text("""
[[operation]]
id = "report-not-written"
kind = "observation"
phrase = "The observatory has no nightly report"
read = { op = "fs.exists", path = "nightly-report.txt" }
compare = { equals = false }
""")
    (host / "tests/observatory.pinball").write_text('test "Empty observatory"\nexpect The observatory has no nightly report\n')
    assert "passed" in run(host, "run")
print("Validated banking, browserless tasks, compiler rejections, failed check aggregation, and external package adoption.")
