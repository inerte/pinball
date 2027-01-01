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
for example in (tasks, banking, branching, ROOT / "examples/helpers"):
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

    helpers = scratch / "helpers"
    shutil.copytree(ROOT / "examples/helpers", helpers, ignore=shutil.ignore_patterns(".pinball"))
    helper_config = helpers / "pinball.toml"
    valid = helper_config.read_text()
    for bad, message in (
        ('create-pickup = "../create-pickup.py"', "must name one file"),
        ('create-pickup = "missing.py"', "path not found"),
        ('create-pickup = "create-pickup.py"\ncreate-pickup = "create-pickup.py"', "duplicate key"),
    ):
        helper_config.write_text(valid.replace('create-pickup = "create-pickup.py"', bad))
        assert message in run(helpers, "check", code=2)
    helper_config.write_text(valid.replace('create-pickup = "create-pickup.py"\n', ""))
    assert "unregistered helper" in run(helpers, "check", code=2)
    helper_config.write_text(valid)
    helper_config.write_text(valid.replace('ready_path = "/health"', 'app_port = 80\nready_path = "/health"'))
    assert "1024 or higher" in run(helpers, "check", code=2)
    helper_config.write_text(valid)
    import hashlib
    import importlib.util
    spec = importlib.util.spec_from_file_location("managed_guest", ROOT / "runtime/managed_guest.py")
    managed_guest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(managed_guest)
    symlink_root = scratch / "helpers-link"
    symlink_root.symlink_to(helpers)
    entry = {
        "create-pickup": {
            "rel_path": "create-pickup.py",
            "digest": hashlib.sha256((helpers / "helpers/create-pickup.py").read_bytes()).hexdigest(),
        }
    }
    assert managed_guest.read_helpers(symlink_root, entry)["create-pickup"] == (helpers / "helpers/create-pickup.py").read_bytes()
    symlink_helpers_dir = scratch / "symlink-helpers-dir"
    symlink_helpers_dir.mkdir()
    (symlink_helpers_dir / "helpers").symlink_to(helpers / "helpers")
    try:
        managed_guest.read_helpers(symlink_helpers_dir, entry)
    except OSError:
        pass
    else:
        raise AssertionError("expected symlinked helpers directory to be rejected")
    executable = helpers / "helpers/create-pickup.py"
    executable.rename(executable.with_suffix(".original"))
    executable.symlink_to(executable.with_suffix(".original"))
    assert "must not traverse symlinks" in run(helpers, "check", code=2)
    try:
        managed_guest.read_helpers(symlink_root, entry)
    except OSError:
        pass
    else:
        raise AssertionError("expected symlinked helper file to be rejected")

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
    # An isolated failure should carry its own machine-readable code.
    extra = branched / "semantics/zz-extra.toml"
    focused = branched / "tests/focused.pinball"
    for code, phrase, params, step, action in (
        ("UNUSED_OPERATION", "I visit", "", 'op = "browser.goto", path = "/visit"', ""),
        ("UNREACHABLE_OPERATION", "", "", 'op = "browser.goto", path = "/visit"', ""),
        ("DUPLICATE_IMPLEMENTATION", "I visit", "", 'path = "/login", op = "browser.goto"', "I visit"),
        ("REDUNDANT_WRAPPER", "I restore {name}", 'name = "quoted"', 'call = "save", text = "{name}"', 'I restore "A"'),
        ("REDUNDANT_WRAPPER", "I visit", "", 'call = "login"', "I visit"),
        ("UNUSED_PARAMETER", "I visit {name}", 'name = "quoted"', 'op = "browser.goto", path = "/visit"', 'I visit "A"'),
    ):
        extra.write_text('[[operation]]\nid = "extra"\nkind = "action"\n'
                         + (f'phrase = "{phrase}"\n' if phrase else "")
                         + f'params = {{ {params} }}\nsteps = [{{ {step} }}]\n')
        focused.write_text('test "Focused"\nfrom "Memory created"\n'
                           + (f'do {action}\n' if action else "")
                           + 'expect The saved memory is "A"\n')
        error = json.loads(run(branched, "compile", "--json", "tests/focused.pinball", code=2))
        assert error["code"] == code and "extra" in error["message"], error
        if code == "DUPLICATE_IMPLEMENTATION":
            assert "login" in error["message"]
        assert "extra" in run(branched, "vocabulary", "extra")

    extra.write_text("""
[[operation]]
id = "extra"
kind = "action"
phrase = "I visit"
steps = [{ call = "helper" }]
[[operation]]
id = "helper"
kind = "action"
steps = [{ call = "save", text = "A" }]
""")
    focused.unlink()
    errors = run(branched, "check", code=2)
    assert all(code in errors for code in ("UNUSED_OPERATION", "UNREACHABLE_OPERATION", "REDUNDANT_WRAPPER"))
    extra.write_text(extra.read_text().replace('steps = [{ call = "helper" }]', 'steps = [{ call = "login" }, { call = "helper" }]'))
    focused.write_text('test "Focused"\nfrom "Memory created"\ndo I visit\nexpect The saved memory is "A"\n')
    run(branched, "check", "--test", "Edit a memory", "--shard", "1/2")
    extra.unlink()
    focused.unlink()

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

    # A value is declared in test order, and each test starts with an empty scope.
    capture = branched / "semantics/capture.toml"
    capture.write_text("""
[[operation]]
id = "current-memory"
kind = "value"
phrase = "the current memory"
read = { op = "browser.text", locator = { testid = "memory" } }

[[operation]]
id = "save-again"
kind = "action"
phrase = "I restore {text}"
params = { text = "quoted" }
steps = [{ call = "save", text = "{text}" }, { call = "memory" }]
""")
    scenario = branched / "tests/capture.pinball"
    header = 'test "Capture"\nfrom "Memory created"\n'
    remember = 'remember the current memory as "original"\n'
    scenario.write_text(header + remember + 'do I restore $original\nexpect The saved memory is $original\n')
    run(branched, "compile", "tests/capture.pinball")
    ir = json.loads((branched / ".pinball/compiled/pinball-ir.json").read_text())
    steps = [g["operations"][0] for g in ir["tests"][0]["groups"]]
    assert steps[0]["as"] == "original"
    assert steps[1]["children"][0]["children"][0]["primitive"]["value"]["$pinballRef"] == "original"
    assert steps[2]["compare"]["equals"]["$pinballRef"] == "original"
    scenario.write_text(header + remember + 'do I restore $original\nexpect The saved memory is "$original"\n')
    run(branched, "check")
    for body, diagnostic in (
        ('remember the current memory', 'expected remember'),
        ('remember the current memory as original', 'expected remember'),
        ('remember the current memory as ""', 'expected remember'),
        ('remember the current memory as "two words"', 'expected remember'),
        (remember + remember, 'duplicate remembered name'),
        ('do I restore $original\n' + remember, 'unknown remembered value'),
        (remember + 'test "Other"\nexpect The saved memory is $original', 'unknown remembered value'),
        (remember + 'expect The saved memory is $original.text', 'unknown remembered value'),
    ):
        scenario.write_text(header + body + '\n')
        assert diagnostic in run(branched, "check", code=2), body
    scenario.write_text('branch "Invalid"\n' + remember)
    assert 'remember is only allowed in tests' in run(branched, "check", code=2)
    scenario.unlink()
    capture.write_text(capture.read_text().replace('op = "browser.text"', 'op = "browser.click"'))
    assert 'capability violation' in run(branched, "check", code=2)
    capture.unlink()

    # state definitions cannot call polled observations (compare.timeout).
    state_timeout = branched / "semantics/state-timeout.toml"
    state_timeout.write_text("""
[[operation]]
id = "polled-check"
kind = "observation"
read = { op = "browser.title" }
compare = { equals = "Ready", timeout = 5000 }

[[operation]]
id = "bad-state"
kind = "state"
phrase = "Bad state"
checks = [{ call = "polled-check" }]
""")
    st_err = json.loads(run(branched, "check", "--json", code=2))
    assert st_err["code"] == "STATE_TIMEOUT" and "polled-check" in st_err["message"], st_err
    state_timeout.unlink()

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
    for required in ("package/managed_guest.py", "package/mock_server.py", "package/guest-adapter.py", "package/managed/init", "package/managed/cdp-relay.py"):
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

    # --test / -t / --device selection and --record / --live guardrails.
    exact = json.loads(run(branching, "explain", "--test", "Edit a memory"))
    assert [t["name"] for t in exact["tests"]] == ["Edit a memory"], exact["tests"]
    assert exact["tests"][0]["cassette"] == "tests/memory/edit-a-memory.json", exact["tests"][0]
    sub = json.loads(run(branching, "explain", "-t", "MEMORY"))
    assert len(sub["tests"]) >= 2 and all("memory" in t["name"].lower() for t in sub["tests"]), sub["tests"]
    assert "no scenarios matched --test" in run(branching, "check", "--test", "does-not-exist", code=2)
    assert "unknown Playwright device" in run(branching, "check", "--device", "iPhone 999", code=2)
    assert "no scenarios matched --device" in run(branching, "check", "--device", "Pixel 7", code=2)
    dev_only = json.loads(run(branching, "explain", "--device", "Desktop Chrome"))
    assert all(len(t["environments"]) == 1 and t["environments"][0]["device"] == "Desktop Chrome" for t in dev_only["tests"])
    assert "cannot be used together" in run(branching, "run", "--record", "--live", code=2)
    assert "--record-all requires --record" in run(branching, "run", "--record-all", code=2)
    assert "requires at least one service" in run(branching, "run", "tests/memory.pinball", "--record", code=2)
    assert "requires at least one service" in run(branching, "run", "--live", code=2)

    mock_proj = scratch / "mock-cli"
    mock_proj.mkdir()
    (mock_proj / "semantics").mkdir()
    (mock_proj / "tests").mkdir()
    (mock_proj / "semantics/api.toml").write_text("""
[[operation]]
id = "stub-api"
kind = "setup"
phrase = "The API returns rate limited"
steps = [{ op = "mock.stub", service = "api", path = "/greet", status = 429, body = { error = "rate_limited" } }]

[[operation]]
id = "api-calls"
kind = "observation"
phrase = "The API was called once"
read = { op = "mock.count", service = "api", method = "POST", path = "/greet" }
compare = { equals = 1 }
""")
    (mock_proj / "tests/api.pinball").write_text('test "Rate limited"\nsetup The API returns rate limited\nexpect The API was called once\n')
    (mock_proj / "pinball.toml").write_text('[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\nfingerprint_inputs = ["app.py"]\n')
    assert "requires [mocks]" in run(mock_proj, "check", code=2)
    (mock_proj / "pinball.toml").write_text(
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\nfingerprint_inputs = ["app.py"]\n'
        '[mocks.services.other]\nupstream = "http://127.0.0.1:9999"\n'
    )
    assert "undeclared mock service" in run(mock_proj, "check", code=2)
    (mock_proj / "pinball.toml").write_text(
        '[matrix]\ndevice = ["Desktop Chrome", "iPhone 15"]\n'
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\nfingerprint_inputs = ["app.py"]\n'
        '[mocks.services.api]\nupstream = "http://127.0.0.1:9999"\n'
    )
    assert "Validated" in run(mock_proj, "check")
    assert "requires targeting a specific .pinball file" in run(mock_proj, "run", "--record", code=2)
    # Multi-device record must be rejected before launching QEMU.
    (mock_proj / "semantics/browser.toml").write_text("""
[[operation]]
id = "open-home"
kind = "action"
phrase = "Open home"
steps = [{ op = "browser.goto", path = "/" }]
""")
    (mock_proj / "tests/multi.pinball").write_text('test "Multi device"\ndo Open home\n')
    assert "single matrix environment per test" in run(mock_proj, "run", "tests/multi.pinball", "--record", code=2)

    # Host mock_server.py unit tests (record, secret redaction, chunked body, replay, miss, stub, transport error).
    import http.server
    import importlib.util
    import socket
    import threading
    import urllib.error
    import urllib.request

    spec = importlib.util.spec_from_file_location("pinball_mock_server", ROOT / "runtime/mock_server.py")
    mock_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mock_mod)

    seen_upstream = []
    upstream_mode = {"fail": False}

    class DummyUpstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b""
            seen_upstream.append({
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": raw.decode("utf-8"),
            })
            if upstream_mode["fail"]:
                self.connection.close()
                return
            reply = json.dumps({"greeting": "hello", "echo_secret": "super-secret-value"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "sid=secret-cookie")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DummyUpstream)
    upstream_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    cassettes_dir = scratch / "cassettes"
    os.environ["PINBALL_VERIFY_SECRET"] = "super-secret-value"
    ms = mock_mod.MockServer({
        "dir": str(cassettes_dir),
        "mode": "replay",
        "services": {
            "api": {
                "upstream": f"http://127.0.0.1:{upstream_port}",
                "upstream_headers": {"authorization": "Bearer ${PINBALL_VERIFY_SECRET}"},
                "redact_headers": ["x-custom-token"],
            }
        },
    })
    try:
        def ctrl(path, payload=None):
            req = urllib.request.Request(
                f"http://127.0.0.1:{ms.control_port}{path}",
                data=None if payload is None else json.dumps(payload).encode("utf-8"),
                headers={} if payload is None else {"Content-Type": "application/json"},
                method="GET" if payload is None else "POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # Test pinball _tcp-bridge round-trip to mock data plane.
        ctrl("/scope", {"kind": "test", "scenario": "Record test", "cassette": "tests/api/rec.json", "mode": "record"})
        raw_req = (
            b"POST /api/greet HTTP/1.1\r\nHost: 10.0.2.100:9300\r\n"
            b"Content-Type: application/json\r\nAuthorization: Bearer guest-dummy\r\n"
            b"X-Custom-Token: custom-secret\r\nTransfer-Encoding: chunked\r\n\r\n"
            b'10\r\n{"name":"world"}\r\n0\r\n\r\n'
        )
        bridged = subprocess.run(
            [BIN, "_tcp-bridge", f"127.0.0.1:{ms.data_port}"],
            input=raw_req, capture_output=True, check=True, timeout=5,
        )
        assert b"200 OK" in bridged.stdout and b'"greeting": "hello"' in bridged.stdout, bridged.stdout
        assert seen_upstream[-1]["auth"] == "Bearer super-secret-value", seen_upstream[-1]
        assert seen_upstream[-1]["body"] == '{"name":"world"}', seen_upstream[-1]
        flushed = ctrl("/flush", {})
        assert flushed["cassette_written"] is True and flushed["recorded_count"] == 1, flushed
        cassette_file = cassettes_dir / "tests/api/rec.json"
        cassette_raw = cassette_file.read_text("utf-8")
        assert "super-secret-value" not in cassette_raw and "custom-secret" not in cassette_raw and "secret-cookie" not in cassette_raw, cassette_raw
        cassette = json.loads(cassette_raw)
        assert cassette["interactions"][0]["request"]["headers"]["authorization"] == "[REDACTED]"
        assert cassette["interactions"][0]["request"]["headers"]["x-custom-token"] == "[REDACTED]"
        assert cassette["interactions"][0]["response"]["headers"]["set-cookie"] == "[REDACTED]"

        # Replay offline + miss detection.
        del os.environ["PINBALL_VERIFY_SECRET"]
        ctrl("/scope", {"kind": "test", "scenario": "Record test", "cassette": "tests/api/rec.json", "mode": "replay"})
        req = urllib.request.Request(
            f"http://127.0.0.1:{ms.data_port}/api/greet",
            data=b'{"name":"world"}', headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200 and json.loads(resp.read())["greeting"] == "hello"
        # Second call misses (cassette had 1 interaction).
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("expected 599 miss")
        except urllib.error.HTTPError as err:
            assert err.code == 599 and b"PINBALL_MOCK_MISS" in err.read()
        assert len(ctrl("/flush", {})["misses"]) == 1

        # Programmatic stub (once + delay_ms + body_text) and reset.
        ctrl("/scope", {"kind": "test", "scenario": "Stub test", "cassette": "tests/api/rec.json", "mode": "replay"})
        ctrl("/stub", {"service": "api", "path": "/greet", "method": "POST", "status": 429, "body": {"error": "slow"}, "once": True, "delay_ms": 20})
        t0 = time.monotonic()
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("expected 429 stub")
        except urllib.error.HTTPError as err:
            assert err.code == 429 and json.loads(err.read())["error"] == "slow"
        assert time.monotonic() - t0 >= 0.015
        # After once=True stub is consumed, cassette handles the next call.
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        ctrl("/stub", {"service": "api", "path": "/greet", "method": "POST", "status": 503, "body_text": "down", "once": False})
        ctrl("/reset", {"service": "api"})
        queried = ctrl("/query", {"service": "api", "method": "POST", "path": "/greet"})
        assert len(queried["requests"]) == 2 and queried["requests"][0]["status"] == 429

        # Transport error prevents overwriting existing cassette during --record.
        os.environ["PINBALL_VERIFY_SECRET"] = "super-secret-value"
        upstream_mode["fail"] = True
        ctrl("/scope", {"kind": "test", "scenario": "Record test", "cassette": "tests/api/rec.json", "mode": "record"})
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("expected 598 transport error")
        except urllib.error.HTTPError as err:
            assert err.code == 598
        flushed_err = ctrl("/flush", {})
        assert flushed_err["cassette_written"] is False and flushed_err["transport_errors"]
        assert cassette_file.read_text("utf-8") == cassette_raw
    finally:
        os.environ.pop("PINBALL_VERIFY_SECRET", None)
        ms.close()
        upstream.shutdown()
        upstream.server_close()

    # browser.upload compile-time validation & branch signature invalidation.
    upload_proj = scratch / "upload-proj"
    shutil.copytree(branching, upload_proj, ignore=shutil.ignore_patterns(".pinball", ".behavior", "node_modules"))
    fixtures = upload_proj / "fixtures"
    fixtures.mkdir()
    sample = fixtures / "sample.png"
    sample.write_bytes(b"\x89PNG\r\n\x1a\nsample-v1")
    outside = scratch / "outside.png"
    outside.write_bytes(b"outside")
    (upload_proj / "semantics/upload.toml").write_text("""
[[operation]]
id = "upload-file"
kind = "action"
phrase = "I upload the file {path}"
params = { path = "quoted" }
steps = [{ op = "browser.upload", locator = { css = "input[type=\\"file\\"]" }, path = "{path}" }]
""")
    (upload_proj / "branches/upload.pinball").write_text(
        'branch "File uploaded"\nfrom "Memory created"\ndo I upload the file "fixtures/sample.png"\n'
    )
    (upload_proj / "tests/upload.pinball").write_text(
        'test "Upload ok"\nfrom "File uploaded"\nexpect The saved memory is "Original memory"\n'
    )
    assert "Validated" in run(upload_proj, "check")
    run(upload_proj, "compile")
    ir_v1 = json.loads((upload_proj / ".pinball/compiled/pinball-ir.json").read_text())
    sig_v1 = ir_v1["branches"]["File uploaded"]["signature"]
    assert "fixtures/sample.png" in sig_v1, sig_v1

    sample.write_bytes(b"\x89PNG\r\n\x1a\nsample-v2-changed")
    run(upload_proj, "compile")
    ir_v2 = json.loads((upload_proj / ".pinball/compiled/pinball-ir.json").read_text())
    sig_v2 = ir_v2["branches"]["File uploaded"]["signature"]
    assert sig_v1 != sig_v2, (sig_v1, sig_v2)

    (upload_proj / "tests/upload-missing.pinball").write_text(
        'test "Missing upload"\nfrom "Memory created"\ndo I upload the file "fixtures/missing.png"\n'
    )
    assert "browser.upload file not found" in run(upload_proj, "check", "tests/upload-missing.pinball", code=2)

    (upload_proj / "tests/upload-escape.pinball").write_text(
        'test "Escaping upload"\nfrom "Memory created"\ndo I upload the file "../outside.png"\n'
    )
    assert "escapes project root" in run(upload_proj, "check", "tests/upload-escape.pinball", code=2)

    (upload_proj / "tests/upload-abs.pinball").write_text(
        f'test "Absolute upload"\nfrom "Memory created"\ndo I upload the file {json.dumps(str(outside))}\n'
    )
    assert "must be relative" in run(upload_proj, "check", "tests/upload-abs.pinball", code=2)

    bad_setup = upload_proj / "semantics/upload-setup.toml"
    bad_setup.write_text("""
[[operation]]
id = "upload-in-setup"
kind = "setup"
phrase = "Upload during setup"
steps = [{ op = "browser.upload", locator = { css = "input[type=\\"file\\"]" }, path = "fixtures/sample.png" }]
""")
    assert "capability violation" in run(upload_proj, "check", code=2)
    bad_setup.unlink()

    # Branch-aware --shard validation and disjoint partitioning.
    for bad in ("0/2", "3/2", "1/0", "bad"):
        assert "invalid --shard" in run(branching, "check", "--shard", bad, code=2), bad
    full_ir = json.loads(run(branching, "explain"))
    shard_1 = json.loads(run(branching, "explain", "--shard", "1/2"))
    shard_2 = json.loads(run(branching, "explain", "--shard", "2/2"))
    all_names = sorted(t["name"] for t in full_ir["tests"])
    s1_names = [t["name"] for t in shard_1["tests"]]
    s2_names = [t["name"] for t in shard_2["tests"]]
    assert sorted(s1_names + s2_names) == all_names, (all_names, s1_names, s2_names)
    assert set(s1_names).isdisjoint(s2_names), (s1_names, s2_names)
    for part in (shard_1, shard_2):
        used_branches = {a for t in part["tests"] for a in t["ancestors"]}
        assert set(part["branches"].keys()) == used_branches, (part["branches"].keys(), used_branches)

print("Validated examples, snapshot-only configs, CLI selection, mock server, compiler rejections, cache pruning, and external package adoption.")
