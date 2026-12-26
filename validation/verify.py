"""Validate public CLI paths, compiler rejections, config rules, and packaged adoption."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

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


banking = ROOT / "examples/banking"
tasks = ROOT / "examples/tasks"
branching = ROOT / "examples/branching"

# CLI error paths.
assert "missing.pinball" in run(tasks, "check", "--json", "tests/missing.pinball", code=2)
assert "unknown semantic ID" in run(tasks, "check", "--affected", "typo-id", code=2)
assert "missing value" in run(tasks, "run", "--affected", code=2)
assert "unexpected argument" in run(tasks, "check", "tests", "extra", code=2)
assert "unexpected option --base-url" in run(tasks, "run", "--base-url", "http://127.0.0.1:8080", code=2)
missing = subprocess.run([BIN, "check", "--root", tasks, "tests/missing.pinball"], capture_output=True, text=True)
assert missing.returncode == 2 and "missing.pinball" in missing.stderr

# All examples validate cleanly and compile with QEMU snapshot IR v2.
for example in (tasks, banking, branching):
    assert "Validated" in run(example, "check")
    compiled = run(example, "compile")
    ir = json.loads((example / ".pinball/compiled/pinball-ir.json").read_text())
    assert ir["version"] == 2 and ir["provider"] == "qemu", (example.name, ir)
assert "replay_provider" not in json.loads(run(branching, "doctor"))

graph = json.loads(run(branching, "branch", "graph", "--json"))
memory = next(branch for branch in graph if branch["name"] == "Memory created")
assert memory["ancestors"] == ["Synthetic account exists", "Onboarding pending"]
assert "Seeded chat" in run(branching, "explain", "--affected", "onboarded")
assert "Edit a memory" not in run(branching, "explain", "--affected", "onboarded").split('"tests":', 1)[1]

# Ensure src/devices.rs stays in sync with @playwright/test built-in devices.
rust_devices = {json.loads(item) for item in re.findall(r'^    (".*"),$', (ROOT / "src/devices.rs").read_text(), re.MULTILINE)}
pw_devices = set(json.loads(subprocess.check_output(
    ["node", "--input-type=module", "-e", "import { devices } from '@playwright/test'; console.log(JSON.stringify(Object.keys(devices)));"],
    cwd=ROOT, text=True,
)))
assert rust_devices == pw_devices, (len(rust_devices), len(pw_devices), rust_devices ^ pw_devices)

with tempfile.TemporaryDirectory(prefix="pinball-validation-") as scratch:
    scratch = Path(scratch)

    # Rejected replay/fixture configs.
    rejected_cfg = scratch / "rejected-cfg"
    shutil.copytree(tasks, rejected_cfg, ignore=shutil.ignore_patterns(".pinball", ".behavior", "node_modules"))
    (rejected_cfg / "pinball.toml").write_text('fixture = "./app.mjs"\n')
    assert "fixture is no longer supported" in run(rejected_cfg, "check", code=2)
    (rejected_cfg / "pinball.toml").write_text('[environment]\nprovider = "replay"\n')
    assert "unsupported environment.provider" in run(rejected_cfg, "check", code=2)

    # Branch dependency & matrix validation.
    branched = scratch / "branching"
    shutil.copytree(branching, branched, ignore=shutil.ignore_patterns(".pinball", ".behavior", "node_modules"))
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
        (original.replace('branch "Onboarding pending"\nfrom "Synthetic account exists"',
                          'branch "Onboarding pending"\nfrom "Synthetic account exists"\n'
                          'matrix\n  device\n    "Desktop Chrome"', 1).replace('branch "Memory created"\nfrom "Onboarding pending"',
                          'branch "Memory created"\nfrom "Onboarding pending"\n'
                          'matrix\n  device\n    "iPhone 15"', 1), "incompatible device matrix"),
    ):
        branches.write_text(change)
        assert diagnostic in run(branched, "check", code=2), diagnostic
    branches.write_text(original)

    pinball_toml = branched / "pinball.toml"
    original_toml = pinball_toml.read_text()
    pinball_toml.write_text('[environment.qemu]\nmanaged_image = ".pinball/guest"\napp_port = 8080\nready_path = "/health"\nfingerprint_inputs = ["app.mjs"]\n')
    missing_device = scratch / "missing-device.pinball"
    missing_device.write_text('test "Missing device"\nfrom "Memory created"\nexpect The saved memory is "Original memory"\n')
    assert "browser scenario requires a device matrix" in run(branched, "check", str(missing_device), code=2)
    pinball_toml.write_text('[matrix]\ndevice = ["iPhone 999"]\n[environment.qemu]\nmanaged_image = ".pinball/guest"\napp_port = 8080\nready_path = "/health"\nfingerprint_inputs = ["app.mjs"]\n')
    assert "unknown Playwright device" in run(branched, "check", str(missing_device), code=2)
    pinball_toml.write_text(original_toml)
    bad_device = scratch / "bad-device.pinball"
    bad_device.write_text('test "Unknown device"\nfrom "Memory created"\nmatrix\n  device\n    "iPhone 999"\nexpect The saved memory is "Original memory"\n')
    assert "unknown Playwright device" in run(branched, "check", str(bad_device), code=2)
    unquoted_device = scratch / "unquoted-device.pinball"
    unquoted_device.write_text('test "Unquoted device"\nfrom "Memory created"\nmatrix\n  device\n    iPhone 15\nexpect The saved memory is "Original memory"\n')
    assert "quoted Playwright device" in run(branched, "check", str(unquoted_device), code=2)
    backend_device = scratch / "backend-device.pinball"
    backend_device.write_text('test "Backend device"\nmatrix\n  device\n    "iPhone 15"\nexpect The task export exists\n')
    assert "device matrix requires browser operations" in run(tasks, "check", str(backend_device), code=2)

    # Cache management must work without dispatching commands to the installed runtime.
    older = scratch / "older-provider"
    older.mkdir()
    (older / "pinball.toml").write_text('[environment.qemu]\ncache = "./cache"\nmax_cache_gib = 3\n')
    empty = json.loads(run(older, "cache", "stats", "--json"))
    assert empty["quota_bytes"] == 3 * 1024**3 and empty["snapshot_count"] == 0
    assert json.loads(run(older, "cache", "list", "--json")) == []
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

    # Negative compiler cases and compile determinism.
    copy = scratch / "tasks"
    shutil.copytree(tasks, copy, ignore=shutil.ignore_patterns(".pinball", ".behavior", "node_modules", "test-results"))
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
    assert "Archive a task" in run(tasks, "explain", "--affected", "archive")
    assert "Export completed task" not in run(tasks, "explain", "--affected", "archive")

    run(copy, "compile", "tests/export.pinball")
    compiled = copy / ".pinball/compiled"
    first = {file.name: file.read_bytes() for file in compiled.iterdir()}
    (compiled / "manifest.json").unlink()
    run(copy, "compile", "tests/export.pinball")
    assert first == {file.name: file.read_bytes() for file in compiled.iterdir()}
    source_map = json.loads((compiled / "source-map.json").read_text())
    entries = source_map["case-0.spec.ts"]
    assert any(entry["behavior"]["file"] == "branches/tasks.pinball" for entry in entries), entries
    assert any(
        entry["behavior"]["file"] == "tests/export.pinball"
        and entry["definition"]["file"] == "semantics/tasks.toml"
        for entry in entries
    ), entries
    non_qemu_prune = json.loads(run(copy, "cache", "prune", "--json"))
    assert non_qemu_prune["removed"] == [] and isinstance(non_qemu_prune["compiled_removed"], list), non_qemu_prune

    # Packaged runtime adoption checks.
    subprocess.check_output(["pnpm", "pack", "--pack-destination", str(scratch)], cwd=ROOT / "runtime", text=True)
    archive = next(scratch.glob("*.tgz"))
    with tarfile.open(archive, "r:gz") as bundle:
        members = {member.name: member for member in bundle.getmembers()}
    for required in ("package/managed_guest.py", "package/guest-adapter.py", "package/managed/init", "package/managed/cdp-relay.py"):
        assert required in members, f"missing {required} in packaged runtime"
    host = scratch / "host"
    host.mkdir()
    run(host, "init", "--runtime", str(archive))
    assert "fixture" not in (host / "pinball.toml").read_text().replace("# ", "")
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

print("Validated examples, snapshot-only configs, compiler rejections, cache pruning, and external package adoption.")
