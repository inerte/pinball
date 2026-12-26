"""Run all three examples and runtime checks in Pinball-managed Linux guests."""
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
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


def run_cli(project, *args, code=0):
    started = time.monotonic()
    cmd = [BIN]
    if "--" in args:
        idx = args.index("--")
        cmd += [*args[:idx], "--root", project, *args[idx:]]
    else:
        cmd += [*args, "--root", project]
    result = subprocess.run(cmd, text=True, capture_output=True)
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
        '<p data-testid="viewport-width"></p><script>document.querySelector(\\\'[data-testid="viewport-width"]\\\').textContent = String(window.innerWidth);</script><p data-testid="memory">',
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
    print(f"managed branching cold: {elapsed:.2f}s (created={created}, tests={len(cases)})", flush=True)

    elapsed, out = run_cli(project, "run", "--json", "--", "--workers=2")
    cases = [e for e in events(out) if e.get("type") == "test"]
    assert len(cases) == 6 and all(c["status"] == "passed" for c in cases), cases
    steps = [s["title"] for c in cases for s in c["steps"]]
    assert sum(s.startswith("Create snapshot") for s in steps) == 0
    assert sum(s.startswith("Restore cached branch") for s in steps) == 6
    print(f"managed branching warm: {elapsed:.2f}s (restored=6, tests={len(cases)})", flush=True)

    # Browser observation primitives + multi-device CDP emulation.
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
""")
    (project / "tests/browser-reads.pinball").write_text("""test "Browser observation primitives"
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
""")
    _, out = run_cli(project, "run", "tests/browser-reads.pinball", "--json")
    reads = [e for e in events(out) if e.get("type") == "test"]
    assert len(reads) == 3 and all(e["status"] == "passed" for e in reads), reads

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


def main():
    scratch_root = ROOT / ".pinball"
    scratch_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_root, prefix="managed-suite-") as directory:
        scratch = Path(directory)
        check_branching(scratch)
        check_tasks(scratch)
        check_banking(scratch)
    print("All managed guest suites (branching, browserless tasks, banking SQLite) passed")


if __name__ == "__main__":
    main()
