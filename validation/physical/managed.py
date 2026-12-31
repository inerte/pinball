"""Run all three examples, mock server, and runtime checks in Pinball-managed Linux guests."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import http.server
import importlib.util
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
BIN = Path(os.environ.get("PINBALL_BIN") or (ROOT / "target/debug/pinball")).resolve()
NEGATIVE = ROOT / "validation/negative"


def _normalize_tarinfo(info):
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    info.mode = 0o755 if (info.mode & 0o111) else 0o644
    return info


def pack_payload(source_files, destination):
    with tarfile.open(destination, "w") as archive:
        for path in source_files:
            archive.add(path, arcname=path.name, filter=_normalize_tarinfo)


def build_guest(payload, output, browser=None):
    cmd = ["python3", ROOT / "runtime/managed_guest.py", "--payload", payload, "--output", output]
    if browser is not None:
        cmd += ["--browser", browser]
    subprocess.run(cmd, check=True)


def prepare_guest(suite_name, bundle, project, guest_cache=None, browser=None):
    if guest_cache is not None:
        guest_cache.mkdir(parents=True, exist_ok=True)
        target = guest_cache / suite_name
        build_guest(bundle, target, browser=browser)
        (project / "guest").symlink_to(target, target_is_directory=True)
    else:
        build_guest(bundle, project / "guest", browser=browser)


def run_cli(project, *args, code=0, env=None):
    started = time.monotonic()
    cmd = [BIN]
    if "--" in args:
        idx = args.index("--")
        cmd += [*args[:idx], "--root", project, *args[idx:]]
    else:
        cmd += [*args, "--root", project]
    result = subprocess.run(cmd, text=True, capture_output=True, env=dict(os.environ, **(env or {})))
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


def check_branching(scratch, guest_cache=None):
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
        '<p data-testid="viewport-width"></p><input type="file" data-testid="file-upload" style="display:none"><p data-testid="uploaded-file"></p><script>const syncWidth = () => { document.querySelector(\\\'[data-testid="viewport-width"]\\\').textContent = String(window.innerWidth); }; syncWidth(); window.addEventListener(\\\'resize\\\', syncWidth);document.querySelector(\\\'[data-testid="file-upload"]\\\').addEventListener(\\\'change\\\', (e) => { const f = e.target.files[0]; document.querySelector(\\\'[data-testid="uploaded-file"]\\\').textContent = f ? f.name + ":" + f.type + ":" + f.size : ""; });</script><p data-testid="memory">',
    )
    (payload / "app.mjs").write_text(app_text)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    prepare_guest("branching", bundle, project, guest_cache=guest_cache)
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
id = "memory-input"
kind = "value"
phrase = "the current memory text"
read = { op = "browser.value", locator = { label = "Memory text" } }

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
remember the current memory text as "original"
do I reopen the memory
expect The saved memory is $original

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
    # Only desktop was warmed above. Mobile must build its entire ancestor chain.
    for case in reads:
        titles = [step["title"] for step in case["steps"]]
        created = [title for title in titles if title.startswith("Create snapshot")]
        if case["title"] == "Mobile width":
            assert created == [
                "Create snapshot Synthetic account exists",
                "Create snapshot Onboarding pending",
                "Create snapshot Memory created",
            ], titles
        else:
            assert not created and "Restore cached branch Memory created" in titles, titles

    _, out = run_cli(project, "run", "tests/browser-reads.pinball", "--test", "Mobile width", "--json")
    mobile = [e for e in events(out) if e.get("type") == "test"]
    assert len(mobile) == 1 and mobile[0]["status"] == "passed", mobile
    titles = [step["title"] for step in mobile[0]["steps"]]
    assert "Restore cached branch Memory created" in titles, titles
    assert not any(title.startswith("Create snapshot") for title in titles), titles

    # Navigation error sanitization (strip query and fragment) and assertion failure screenshot artifact.
    (project / "semantics/navigation.toml").write_text("""
[[operation]]
id = "unsafe-port-navigation"
kind = "action"
phrase = "Navigate to the unavailable page"
steps = [{ op = "browser.goto", path = "http://127.0.0.1:1/example?token=remove-me#hidden" }]
""")
    (project / "tests/diagnostics.pinball").write_text(
        'test "Navigation diagnostics"\n'
        'do Navigate to the unavailable page\n\n'
        'test "Intentional failure"\n'
        'from "Memory created"\n'
        'expect The saved memory is "Wrong"\n'
    )
    _, failed_out = run_cli(project, "run", "tests/diagnostics.pinball", "--unsafe-artifacts", "--json", "--", "--workers=2", code=1)
    diag_tests = {e["title"]: e for e in events(failed_out) if e.get("type") == "test"}
    assert len(diag_tests) == 2 and all(e["status"] != "passed" for e in diag_tests.values()), diag_tests
    nav_text = json.dumps(diag_tests["Navigation diagnostics"])
    assert "ERR_UNSAFE_PORT" in nav_text and "browser.goto failed" in nav_text, nav_text
    assert "remove-me" not in nav_text and "#hidden" not in nav_text, nav_text
    failed_test = diag_tests["Intentional failure"]
    assert any(path.endswith(".png") for path in failed_test["attachments"]), failed_test
    print("managed branching primitives, devices, nav diagnostics, and screenshot artifact passed", flush=True)


def check_tasks(scratch, guest_cache=None):
    project = scratch / "tasks"
    project.mkdir()
    example = copy_example("tasks", project)
    payload = project / "payload"
    payload.mkdir()
    for name in ("app.mjs", "provision", "start"):
        shutil.copyfile(example / name, payload / name)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    prepare_guest("tasks", bundle, project, guest_cache=guest_cache, browser="none")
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


def check_banking(scratch, guest_cache=None):
    project = scratch / "banking"
    project.mkdir()
    example = copy_example("banking", project)
    payload = project / "payload"
    payload.mkdir()
    for name in ("app.py", "provision", "start"):
        shutil.copyfile(example / name, payload / name)
    bundle = project / "app.tar"
    pack_payload(sorted(payload.iterdir()), bundle)
    prepare_guest("banking", bundle, project, guest_cache=guest_cache)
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


def check_mocks(scratch, guest_cache=None):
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
    prepare_guest("mocks", bundle, project, guest_cache=guest_cache, browser="none")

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


def helper_project(scratch, name, browser=False):
    project = scratch / name
    project.mkdir()
    example = copy_example("helpers", project)
    shutil.copytree(example / "helpers", project / "helpers")
    for filename in ("app.py", "start", "provision", "pinball.toml"):
        shutil.copy2(example / filename, project / filename)
    config = project / "pinball.toml"
    config.write_text(config.read_text().replace('".pinball/guest"', '"guest"') + 'cache = "cache"\n')
    if browser:
        provision = project / "provision"
        provision.write_text(provision.read_text() +
                             "apt-get -q -y install --no-install-recommends chromium\n")
        start = project / "start"
        start.write_text('#!/bin/sh\nset -eu\ntest "$(id -u):$(id -g)" = "65534:65534"\n'
                         'cd data\ntest -w .\nexec python3 ../app.py\n')
    bundle = project / "app.tar"
    pack_payload([project / name for name in ("app.py", "start", "provision")], bundle)

    return project, config, bundle


def check_helpers(scratch, guest_cache=None):
    project, config, bundle = helper_project(scratch, "helpers")

    def build():
        options = ["--cache", str(guest_cache / "helper-base")] if guest_cache else []
        run_cli(project, "guest", "build", "--payload", str(bundle), "--browser", "none", *options)

    config.write_text(config.read_text().replace("[helpers]", '[helpers]\nfail = "fail.py"\nslow = "slow.py"'))
    for name, body in (
        ("fail", 'print("HELPER_PRIVATE_STDOUT")\nprint("HELPER_PRIVATE_STDERR", file=__import__("sys").stderr)\nraise SystemExit(17)\n'),
        ("slow", 'import subprocess, time\nsubprocess.Popen(["/bin/sleep", "60"], start_new_session=True)\ntime.sleep(60)\n'),
    ):
        script = project / "helpers" / f"{name}.py"
        script.write_text("#!/usr/bin/env python3\n" + body)
        script.chmod(0o755)
        (project / "semantics" / f"{name}.toml").write_text(
            f'[[operation]]\nid = "{name}"\nkind = "action"\nphrase = "I run {name}"\n'
            f'steps = [{{ op = "helper.run", name = "{name}", timeout = 750 }}]\n'
        )
        (project / "tests" / f"{name}.pinball").write_text(f'test "Run {name}"\ndo I run {name}\n')

    build()
    for expected in ("Create snapshot", "Restore cached branch"):
        _, output = run_cli(project, "run", "tests/pickup.pinball", "--json", "--", "--workers=2")
        cases = [event for event in events(output) if event.get("type") == "test"]
        assert len(cases) == 2 and all(case["status"] == "passed" for case in cases), output
        assert expected in output, output
    for name, expected in (("fail", "exited with status 17"), ("slow", "timed out after 750 ms")):
        _, output = run_cli(project, "run", f"tests/{name}.pinball", "--json", code=1)
        assert expected in output and "HELPER_PRIVATE_" not in output, output
        assert f"tests/{name}.pinball" in output and f"semantics/{name}.toml" in output, output

    script = project / "helpers/create-pickup.py"
    script.write_text(script.read_text() + "\n# changed helper revision\n")
    _, output = run_cli(project, "run", "tests/pickup.pinball", "--json", code=3)
    assert "registered helpers changed" in output, output
    build()
    _, output = run_cli(project, "run", "tests/pickup.pinball", "--json")
    assert "Create snapshot" in output, output
    print("Managed helper execution, cleanup, clone isolation and invalidation passed", flush=True)


def check_browser_helpers(scratch, guest_cache=None):
    project, config, bundle = helper_project(scratch, "helper-browser", browser=True)
    config.write_text(config.read_text() + '\n[matrix]\ndevice = ["Desktop Chrome"]\n')
    (project / "semantics/board.toml").write_text("""
[[operation]]
id = "open-board"
kind = "action"
phrase = "I open the pickup board"
steps = [{ op = "browser.goto", path = "/" }]

[[operation]]
id = "create-on-board"
kind = "action"
phrase = "I create a pickup from the board"
steps = [{ op = "browser.click", locator = { role = "button", name = "Create pickup" } }]

[[operation]]
id = "board-states"
kind = "observation"
phrase = "The pickup board shows {states}"
params = { states = "quoted" }
read = { op = "browser.text", locator = { testid = "pickups" } }
compare = { equals = "{states}", timeout = 3000 }
""")
    branch = project / "branches/pickup.pinball"
    branch.write_text(branch.read_text().replace(
        "do I create a pickup",
        'do I open the pickup board\nexpect The pickup board shows "No pickups"\n'
        'do I create a pickup\ndo I open the pickup board\nexpect The pickup board shows "ready"',
    ))
    tests = project / "tests/pickup.pinball"
    text = tests.read_text()
    for outcome in ("completed", "cancelled"):
        text = text.replace(f"expect The pickup is {outcome}",
                            f'expect The pickup is {outcome}\ndo I open the pickup board\n'
                            f'expect The pickup board shows "{outcome}"\n'
                            f'do I create a pickup from the board\n'
                            f'expect The pickup board shows "{outcome}, ready"')
    # Both clones must start on the captured page before operating on the saved pickup ID.
    text = text.replace('from "A pickup is ready"\nexpect The pickup is ready',
                        'from "A pickup is ready"\nexpect The pickup board shows "ready"\nexpect The pickup is ready')
    tests.write_text(text)
    options = ["--cache", str(guest_cache / "helper-base")] if guest_cache else []
    run_cli(project, "guest", "build", "--payload", str(bundle), *options)
    for cold in (True, False):
        _, output = run_cli(project, "run", "--json", "--", "--workers=2")
        cases = [event for event in events(output) if event.get("type") == "test"]
        assert len(cases) == 2 and all(case["status"] == "passed" for case in cases), output
        assert output.count("Create snapshot A pickup is ready") == int(cold), output
        assert output.count("Restore cached branch A pickup is ready") == 2, output
    print("Managed Chromium helper execution, writable app data and sibling restores passed", flush=True)


SUITES = {
    "branching": check_branching,
    "banking": check_banking,
    "tasks": check_tasks,
    "mocks": check_mocks,
    "helpers": check_helpers,
    "helper-browser": check_browser_helpers,
}
SUITE_ORDER = ("branching", "tasks", "banking", "mocks", "helpers", "helper-browser")


def warm_shared_downloads():
    spec = importlib.util.spec_from_file_location("pinball_managed_guest", ROOT / "runtime/managed_guest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    profile = mod.host_profile()
    cache = mod.default_cache()
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    mod.boot_files(cache, profile)
    mod.debian_archive(cache, profile["debian_layer"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        nargs="+",
        choices=("all", *SUITE_ORDER),
        default=["all"],
        help="Suites to run (default: all)",
    )
    parser.add_argument(
        "--guest-cache",
        type=Path,
        default=None,
        help="Directory to store and reuse built example guest images",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help="Maximum concurrent suites (default: 2 when running multiple suites, else 1)",
    )
    args = parser.parse_args()
    if "all" in args.suite:
        selected = list(SUITE_ORDER)
    else:
        requested = set(args.suite)
        selected = [name for name in SUITE_ORDER if name in requested]
    guest_cache = args.guest_cache.resolve() if args.guest_cache is not None else None
    jobs = args.jobs if args.jobs is not None else (2 if len(selected) > 1 else 1)
    if jobs < 1:
        parser.error("--jobs must be >= 1")
    if jobs > 1 and len(selected) > 1:
        warm_shared_downloads()

    scratch_root = ROOT / ".pinball"
    scratch_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_root, prefix="managed-suite-") as directory:
        scratch = Path(directory)
        if jobs == 1 or len(selected) == 1:
            for name in selected:
                SUITES[name](scratch, guest_cache=guest_cache)
        else:
            with ThreadPoolExecutor(max_workers=min(jobs, len(selected))) as pool:
                futures = [pool.submit(SUITES[name], scratch, guest_cache=guest_cache) for name in selected]
                for future in futures:
                    future.result()
    print(f"All managed guest suites ({', '.join(selected)}) passed")


if __name__ == "__main__":
    main()
