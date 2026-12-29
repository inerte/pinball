"""Run all three examples, mock server, and runtime checks in Pinball-managed Linux guests."""
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "target/debug/pinball"
NEGATIVE = ROOT / "validation/negative"


def pack_payload(source_files, destination):
    with tarfile.open(destination, "w") as archive:
        for path in source_files:
            archive.add(path, arcname=path.name)


def build_guest(payload, output, browser=None):
    cmd = ["python3", ROOT / "runtime/managed_guest.py", "--payload", payload, "--output", output]
    if browser is not None:
        cmd += ["--browser", browser]
    subprocess.run(cmd, check=True)


def run_cli(project, *args, code=0, env=None):
    started = time.monotonic()
    cmd = [BIN]
    if "--" in args:
        idx = args.index("--")
        cmd += [*args[:idx], "--root", project, *args[idx:]]
    else:
        cmd += [*args, "--root", project]
    result = subprocess.run(cmd, text=True, capture_output=True, env=os.environ | (env or {}))
    elapsed = time.monotonic() - started
    assert result.returncode == code, (args, result.returncode, result.stdout, result.stderr)
    return elapsed, result.stdout + result.stderr


def events(output):
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def copy_example(name, destination):
    example = ROOT / "examples" / name
    for folder in ("branches", "semantics", "tests"):
        shutil.copytree(example / folder, destination / folder)
    (destination / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    return example


def check_branching(scratch):
    project = scratch / "branching"
    project.mkdir()
    example = copy_example("branching", project)
    payload = project / "payload"
    payload.mkdir()
    for name in ("provision", "start"):
        shutil.copyfile(example / name, payload / name)
    app_text = (example / "app.mjs").read_text()
    app_text = app_text.replace(
        "return send(200, '<h1>' + (account.onboarded ? 'Memory' : 'Onboarding') + '</h1>'",
        "return send(200, '<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>Memory</title><h1>' + (account.onboarded ? 'Memory' : 'Onboarding') + '</h1>'",
    ).replace(
        '<p data-testid="memory">',
        '<p data-testid="viewport-width"></p><input type="file" data-testid="file-upload" style="display:none"><p data-testid="uploaded-file"></p><script>document.querySelector(\\\'[data-testid="viewport-width"]\\\').textContent = String(window.innerWidth);document.querySelector(\\\'[data-testid="file-upload"]\\\').addEventListener(\\\'change\\\', (e) => { const f = e.target.files[0]; document.querySelector(\\\'[data-testid="uploaded-file"]\\\').textContent = f ? f.name + ":" + f.type + ":" + f.size : ""; });</script><p data-testid="memory">',
    )
    (payload / "app.mjs").write_text(app_text)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    build_guest(bundle, project / "guest")
    (project / "pinball.toml").write_text(
        '[matrix]\ndevice = ["Desktop Chrome"]\n'
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\n'
        'fingerprint_inputs = ["payload"]\ncache = "cache"\nmax_cache_gib = 12\n'
    )

    elapsed, out = run_cli(project, "run", "--json", "--", "--workers=2")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 6 and all(c["status"] == "passed" for c in cases), cases
    steps = [s["title"] for c in cases for s in c["steps"]]
    created = sum(s.startswith("Create snapshot") for s in steps)
    assert created == 4, f"Expected 4 snapshots on cold branching run, got {created}"
    for case in cases:
        branch_steps = [
            s["title"]
            for s in case["steps"]
            if s["title"].startswith(("Restore cached branch", "Create snapshot"))
        ]
        for prev, curr in zip(branch_steps, branch_steps[1:]):
            assert not (
                prev.startswith("Restore cached branch")
                and curr.startswith("Restore cached branch")
            ), f"Redundant consecutive restore in {case['title']}: {branch_steps}"
    print(f"managed branching cold: {elapsed:.2f}s (created={created}, tests={len(cases)})", flush=True)

    # On macOS (mmap-v2), confirm tiny vmstate.bin and immutable ram.bin across concurrent warm runs.
    import hashlib
    import platform
    use_mmap_ram = platform.system() == "Darwin"
    ram_hashes = {}
    if use_mmap_ram:
        for vmstate_path in sorted((project / "cache").rglob("vmstate.bin")):
            assert vmstate_path.stat().st_size < 50 * 1024 * 1024, (vmstate_path, vmstate_path.stat().st_size)
            ram_path = vmstate_path.with_name("ram.bin")
            assert ram_path.is_file(), f"Missing ram.bin beside {vmstate_path}"
            h = hashlib.sha256()
            with ram_path.open("rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            ram_hashes[ram_path] = h.hexdigest()
        assert len(ram_hashes) == 4, f"Expected 4 cached ram.bin files, got {len(ram_hashes)}"

    elapsed, out = run_cli(project, "run", "--json", "--", "--workers=2")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 6 and all(c["status"] == "passed" for c in cases), cases
    steps = [s["title"] for c in cases for s in c["steps"]]
    assert sum(s.startswith("Create snapshot") for s in steps) == 0
    assert sum(s.startswith("Restore cached branch") for s in steps) == 6
    for ram_path, expected_hash in ram_hashes.items():
        h = hashlib.sha256()
        with ram_path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        assert h.hexdigest() == expected_hash, f"Cached ram.bin mutated during concurrent leaf restores: {ram_path}"
    suffix = ", ram.bin immutable" if use_mmap_ram else ""
    print(f"managed branching warm: {elapsed:.2f}s (restored=6, tests={len(cases)}{suffix})", flush=True)

    # Browser observation primitives + multi-device CDP emulation + CDP file upload.
    fixtures = project / "fixtures"
    fixtures.mkdir()
    sample_png = fixtures / "sample.png"
    sample_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-pinball-upload-test"
    sample_png.write_bytes(sample_bytes)
    (project / "semantics/browser-reads.toml").write_text("""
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

[[operation]]
id = "viewport-width"
kind = "observation"
phrase = "The viewport width is {width}"
params = { width = "string" }
read = { op = "browser.text", locator = { testid = "viewport-width" } }
compare = { equals = "{width}", timeout = 5000 }

[[operation]]
id = "upload-sample"
kind = "action"
phrase = "I upload the sample image {path}"
params = { path = "quoted" }
steps = [{ op = "browser.upload", locator = { testid = "file-upload" }, path = "{path}" }]

[[operation]]
id = "uploaded-file-summary"
kind = "observation"
phrase = "The uploaded file summary is {summary}"
params = { summary = "quoted" }
read = { op = "browser.text", locator = { testid = "uploaded-file" } }
compare = { equals = "{summary}", timeout = 5000 }
""")
    (project / "tests/browser-reads.pinball").write_text(f"""test "Browser observation primitives"
from "Memory created"
expect
  The page title is Memory
  The page path is /memory
  The full URL contains /memory
  The memory input has Original memory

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

test "CDP file upload"
from "Memory created"
do I upload the sample image "fixtures/sample.png"
expect The uploaded file summary is "sample.png:image/png:{len(sample_bytes)}"
""")
    _, out = run_cli(project, "run", "tests/browser-reads.pinball", "--json")
    reads = [e for e in events(out) if e.get("type") == "test"]
    assert len(reads) == 4 and all(e["status"] == "passed" for e in reads), reads

    # Navigation error sanitization (strip query and fragment).
    (project / "semantics/navigation.toml").write_text("""
[[operation]]
id = "unsafe-port-navigation"
kind = "action"
phrase = "Navigate to the unavailable page"
steps = [{ op = "browser.goto", path = "http://127.0.0.1:1/example?token=remove-me#hidden" }]
""")
    (project / "tests/navigation.pinball").write_text('test "Navigation diagnostics"\ndo Navigate to the unavailable page\n')
    _, failed_nav = run_cli(project, "run", "tests/navigation.pinball", "--json", code=1)
    assert "ERR_UNSAFE_PORT" in failed_nav and "browser.goto failed" in failed_nav, failed_nav
    assert "remove-me" not in failed_nav and "#hidden" not in failed_nav, failed_nav

    # Assertion failure screenshot attachment when --unsafe-artifacts is passed.
    (project / "tests/failing.pinball").write_text(
        'test "Intentional failure"\nfrom "Memory created"\nexpect The saved memory is "Wrong"\n'
    )
    _, failed_out = run_cli(project, "run", "tests/failing.pinball", "--unsafe-artifacts", "--json", code=1)
    failed_test = next(e for e in events(failed_out) if e.get("type") == "test")
    assert any(path.endswith(".png") for path in failed_test["attachments"]), failed_test
    print("managed branching primitives, devices, nav diagnostics, and screenshot artifact passed", flush=True)

    # Verify share_snapshots_across_devices reuses VM snapshots across Desktop Chrome and iPhone 15.
    (project / "pinball.toml").write_text(
        '[matrix]\ndevice = ["Desktop Chrome", "iPhone 15"]\n'
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\n'
        'fingerprint_inputs = ["payload"]\ncache = "cache-shared"\nmax_cache_gib = 12\n'
        'share_snapshots_across_devices = true\n'
    )
    (project / "semantics/shared-nav.toml").write_text("""
[[operation]]
id = "open-memory-page"
kind = "action"
phrase = "I open the memory page"
steps = [{ op = "browser.goto", path = "/memory" }]
""")
    (project / "tests/shared-devices.pinball").write_text("""test "Shared desktop viewport"
from "Memory created"
matrix
  device
    "Desktop Chrome"
do I open the memory page
expect The viewport width is 1280

test "Shared mobile viewport"
from "Memory created"
matrix
  device
    "iPhone 15"
do I open the memory page
expect The viewport width is 393
""")
    elapsed, out = run_cli(project, "run", "tests/shared-devices.pinball", "--json", "--", "--workers=2")
    shared_cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(shared_cases) == 2 and all(c["status"] == "passed" for c in shared_cases), shared_cases
    shared_created = sum(s["title"].startswith("Create snapshot") for c in shared_cases for s in c["steps"])
    assert shared_created == 3, f"Expected 3 shared snapshots across 2 devices, got {shared_created}"
    print(f"managed shared-device snapshots: {elapsed:.2f}s (created={shared_created}, devices=2)", flush=True)


def check_tasks(scratch):
    project = scratch / "tasks"
    project.mkdir()
    example = copy_example("tasks", project)
    payload = project / "payload"
    payload.mkdir()
    for name in ("app.mjs", "provision", "start"):
        shutil.copyfile(example / name, payload / name)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    build_guest(bundle, project / "guest", browser="none")
    (project / "pinball.toml").write_text(
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\n'
        'guest_adapter_port = 9230\nfingerprint_inputs = ["payload"]\ncache = "cache"\nmax_cache_gib = 12\n'
    )

    elapsed, out = run_cli(project, "run", "tests/export.pinball", "--json")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 2 and all(c["status"] == "passed" for c in cases), cases
    print(f"managed tasks (browserless): {elapsed:.2f}s (tests={len(cases)})", flush=True)

    shutil.copyfile(NEGATIVE / "multiple.pinball", project / "tests/multiple.pinball")
    _, failed_out = run_cli(project, "run", "tests/multiple.pinball", "--json", code=1)
    failed_test = next(e for e in events(failed_out) if e.get("type") == "test")
    assert all(name in failed_test["errors"][0] for name in ("export-exists", "export-contains")), failed_test
    assert len(failed_test["steps"]) == 1, failed_test
    print("managed tasks multi-failure aggregation passed", flush=True)


def check_banking(scratch):
    project = scratch / "banking"
    project.mkdir()
    example = copy_example("banking", project)
    payload = project / "payload"
    payload.mkdir()
    for name in ("app.py", "provision", "start"):
        shutil.copyfile(example / name, payload / name)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    build_guest(bundle, project / "guest")
    (project / "pinball.toml").write_text(
        '[matrix]\ndevice = ["Desktop Chrome"]\n'
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\n'
        'guest_adapter_port = 9230\nfingerprint_inputs = ["payload"]\ncache = "cache"\nmax_cache_gib = 12\n'
    )

    elapsed, out = run_cli(project, "run", "tests/transfer.pinball", "--json")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 3 and all(c["status"] == "passed" for c in cases), cases
    assert {c["environment"] for c in cases if c["title"] == "Transfer $25"} == {
        "chromium-light-desktop-chrome",
        "chromium-dark-desktop-chrome",
    }, cases
    print(f"managed banking: {elapsed:.2f}s (tests={len(cases)})", flush=True)

    (project / "tests/actor.pinball").write_text(
        'test "Wrong sender"\nfrom "Accounts initialized"\ndo Alice opens the application\ndo Alice opens Transfer\ndo Bob sends $25 to Alice\n'
    )
    _, rejected_out = run_cli(project, "run", "tests/actor.pinball", "--json", code=1)
    rejected = next(e for e in events(rejected_out) if e.get("type") == "test")
    assert "authenticated" in rejected["errors"][0], rejected
    assert "browser.fill" not in json.dumps(rejected["steps"]), rejected
    print("managed banking actor check passed", flush=True)


def check_mocks(scratch):
    project = scratch / "mocks"
    project.mkdir()
    (project / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    payload = project / "payload"
    payload.mkdir()
    (payload / "provision").write_text("#!/bin/sh\nset -eu\n")
    (payload / "start").write_text("#!/bin/sh\nset -eu\nexec python3 /app/app.py\n")
    (payload / "app.py").write_text("""
import http.server, json, os, urllib.error, urllib.request

MOCK_BASE = os.environ["PINBALL_MOCK_URL"].rstrip("/")

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args): pass
    def _send(self, status, data):
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})
    def do_POST(self):
        if self.path != "/call":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b'{}'
        req = urllib.request.Request(
            MOCK_BASE + "/upstream/greet",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer guest-dummy"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                self._send(200, {"upstream_status": resp.status, "upstream_body": json.loads(resp.read())})
        except urllib.error.HTTPError as err:
            self._send(200, {"upstream_status": err.code, "upstream_body": json.loads(err.read())})

http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
""")
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    build_guest(bundle, project / "guest", browser="none")

    (project / "branches").mkdir()
    (project / "semantics").mkdir()
    (project / "tests").mkdir()
    (project / "semantics/mock.toml").write_text("""
[[operation]]
id = "app-healthy"
kind = "observation"
phrase = "The mock app is healthy"
read = { op = "http.read", path = "/health", result = "status" }
compare = { equals = 200 }

[[operation]]
id = "stub-rate-limit"
kind = "setup"
phrase = "The upstream returns rate limited"
steps = [{ op = "mock.stub", service = "upstream", path = "/greet", method = "POST", status = 429, body = { error = "rate_limited" }, once = true }]

[[operation]]
id = "call-upstream"
kind = "action"
phrase = "Call the upstream for {name}"
params = { name = "quoted" }
steps = [{ op = "http.request", path = "/call", method = "POST", body = { name = "{name}" }, status = 200 }]

[[operation]]
id = "upstream-called-once"
kind = "observation"
phrase = "The upstream was called once"
read = { op = "mock.count", service = "upstream", method = "POST", path = "/greet" }
compare = { equals = 1 }

[[operation]]
id = "upstream-received-name"
kind = "observation"
phrase = "The upstream received name {name}"
params = { name = "quoted" }
read = { op = "mock.request", service = "upstream", method = "POST", path = "/greet", part = "body", field = "/name" }
compare = { equals = "{name}" }

[[operation]]
id = "upstream-returned-status"
kind = "observation"
phrase = "The upstream returned status {code}"
params = { code = "integer" }
read = { op = "mock.request", service = "upstream", method = "POST", path = "/greet", part = "status" }
compare = { equals = "{code}" }
""")
    (project / "branches/ready.pinball").write_text('branch "Mock app ready"\nexpect The mock app is healthy\n')
    (project / "tests/mock.pinball").write_text("""test "Recorded greeting"
from "Mock app ready"
do Call the upstream for "Pinball"
expect
  The upstream was called once
  The upstream received name "Pinball"
  The upstream returned status 200

test "Handles upstream rate limit"
from "Mock app ready"
setup The upstream returns rate limited
do Call the upstream for "Pinball"
expect
  The upstream was called once
  The upstream received name "Pinball"
  The upstream returned status 429
""")

    seen_auth = []

    class DummyUpstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_POST(self):
            seen_auth.append(self.headers.get("Authorization"))
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length))
            reply = json.dumps({"message": f"Hello {data['name']}"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DummyUpstream)
    upstream_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    (project / "pinball.toml").write_text(
        '[environment.qemu]\nmanaged_image = "guest"\napp_port = 8080\nready_path = "/health"\n'
        'fingerprint_inputs = ["payload"]\ncache = "cache"\nmax_cache_gib = 12\nmax_concurrent = 2\n'
        f'[mocks.services.upstream]\nupstream = "http://127.0.0.1:{upstream_port}"\n'
        'upstream_headers = { "authorization" = "Bearer ${PINBALL_TEST_SECRET}" }\n'
    )
    try:
        elapsed, out = run_cli(
            project, "run", "tests/mock.pinball", "--test", "Recorded greeting", "--record", "--json",
            env={"PINBALL_TEST_SECRET": "host-secret-token"},
        )
        rec = next(e for e in events(out) if e.get("type") == "test")
        assert rec["status"] == "passed", rec
        assert seen_auth == ["Bearer host-secret-token"], seen_auth
        cassette = project / "mocks/cassettes/tests/mock/recorded-greeting.json"
        assert cassette.is_file(), cassette
        raw_cassette = cassette.read_text("utf-8")
        assert "host-secret-token" not in raw_cassette, raw_cassette
        assert json.loads(raw_cassette)["interactions"][0]["request"]["headers"]["authorization"] == "[REDACTED]"
        print(f"managed mock record: {elapsed:.2f}s", flush=True)
    finally:
        upstream.shutdown()
        upstream.server_close()

    # Run both tests in parallel completely offline; parent branch snapshot must be reused.
    elapsed, out = run_cli(project, "run", "tests/mock.pinball", "--json", "--", "--workers=2")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 2 and all(c["status"] == "passed" for c in cases), cases
    steps = [s["title"] for c in cases for s in c["steps"]]
    assert sum(s.startswith("Create snapshot") for s in steps) == 0, steps
    assert sum(s.startswith("Restore cached branch") for s in steps) == 2, steps
    print(f"managed mock offline replay + parallel stub: {elapsed:.2f}s (restored=2, tests=2)", flush=True)

    # Recording with a missing required host env var must surface PINBALL_MOCK_ERROR and leave the cassette intact.
    cassette = project / "mocks/cassettes/tests/mock/recorded-greeting.json"
    before_cassette = cassette.read_text("utf-8")
    _, missing_env_out = run_cli(
        project, "run", "tests/mock.pinball", "--test", "Recorded greeting", "--record", "--json",
        code=1, env={"PINBALL_TEST_SECRET": ""},
    )
    assert "PINBALL_MOCK_ERROR:" in missing_env_out and "PINBALL_TEST_SECRET" in missing_env_out, missing_env_out
    assert cassette.read_text("utf-8") == before_cassette
    print("managed mock missing-env transport diagnostic passed", flush=True)


def main():
    scratch_root = ROOT / ".pinball"
    scratch_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_root, prefix="managed-suite-") as directory:
        scratch = Path(directory)
        check_branching(scratch)
        check_tasks(scratch)
        check_banking(scratch)
        check_mocks(scratch)
    print("All managed guest suites (branching, browserless tasks, banking SQLite, mocks) passed")


if __name__ == "__main__":
    main()
