"""Run Pinball itself against the QEMU branching example on Apple Silicon."""
import argparse
import json
import re
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from probe import HERE, ROOT, WORK


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--binary", type=Path, default=ROOT / "target/debug/pinball")
parser.add_argument("--chromium-version", default="149.0.7827.53")
parser.add_argument("--diagnostics", action="store_true")
parser.add_argument("--quick", action="store_true")
parser.add_argument("--extended", action="store_true")
options = parser.parse_args()
def execute(project, *args, **kwargs):
    binary = str(options.binary.resolve())
    return subprocess.run([binary, *args, "--root", project], text=True, capture_output=True, **kwargs)


def run(project, label, *args):
    start = time.monotonic()
    result = execute(project, "run", "--json", *args)
    elapsed = time.monotonic() - start
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    tests = [event for event in map(json.loads, result.stdout.splitlines()) if event["type"] == "test"]
    assert len(tests) == 6 and all(test["status"] == "passed" for test in tests), tests
    steps = [step["title"] for test in tests for step in test["steps"]]
    if label == "cold cache":
        assert "Snapshot estimate for" in result.stderr, result.stderr
    created = sum(step.startswith("Create snapshot") for step in steps)
    restored = sum(step.startswith("Restore cached branch") for step in steps)
    print(f"{label}: {elapsed:.3f}s, created={created}, restored={restored}, tests={len(tests)}", flush=True)
    return created, restored, elapsed


def main():
    subprocess.run([sys.executable, HERE / "browser-probe.py", "--prepare", "--branching"], check=True)
    with tempfile.TemporaryDirectory(dir=WORK, prefix="framework-") as directory:
        project = Path(directory)
        example = ROOT / "examples/branching"
        for folder in ("branches", "tests", "semantics"):
            shutil.copytree(example / folder, project / folder)
        definitions = project / "semantics" / "guest.toml"
        definitions.write_text("""
[[operation]]
id = "initialize-local-db"
kind = "setup"
phrase = "Initialize the guest database"
steps = [{ op = "sqlite.exec", sql = "CREATE TABLE sentinel(value INTEGER)" }]

[[operation]]
id = "guest-marker"
kind = "observation"
phrase = "Guest marker exists"
read = { op = "fs.exists", path = "guest-ready" }
compare = { equals = true }

[[operation]]
id = "guest-empty"
kind = "observation"
phrase = "The guest database is empty"
read = { op = "sqlite.read", sql = "SELECT count(*) FROM sentinel" }
compare = { equals = 0 }
""")
        account = project / "branches/account.pinball"
        account.write_text(account.read_text().replace("setup The synthetic account exists",
            "setup\n  The synthetic account exists\n  Initialize the guest database\nexpect\n"
            "  Guest marker exists\n  The guest database is empty"))
        (project / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
        (project / "pinball.toml").write_text(f'''
[environment]
provider = "qemu"

[matrix]
device = ["Desktop Chrome"]

[environment.qemu]
kernel = {json.dumps(str(WORK / "boot/vmlinuz-virt"))}
initrd = {json.dumps(str(WORK / "browser-initramfs"))}
disk = {json.dumps(str(WORK / "branching-root.qcow2"))}
kernel_args = "console=ttyAMA0 rdinit=/pinball-probe quiet"
browser_version = {json.dumps(options.chromium_version)}
fingerprint_inputs = [{json.dumps(str(example / "app.mjs"))}, "app-revision"]
ready_path = "/health"
guest_adapter_port = 9230
timeout_seconds = 90
cache = "./cache"
max_cache_gib = 16
''')
        (project / "app-revision").write_text("one")
        if options.diagnostics:
            configuration = project / "pinball.toml"
            valid = configuration.read_text()
            for setting, value, expected in (
                ("ready_path", '"/nonexistent-readiness"', "Guest application readiness failed"),
                ("cdp_port", "9224", "Chromium/CDP unavailable"),
            ):
                configuration.write_text(re.sub(rf"^{setting} = .*", f"{setting} = {value}", valid, flags=re.M)
                    + ("cdp_port = 9224\n" if setting == "cdp_port" else ""))
                settings = configuration.read_text().replace("timeout_seconds = 90", "timeout_seconds = 3")
                configuration.write_text(settings)
                result = execute(project, "run", "tests/chat.pinball", "--json")
                assert result.returncode == 3 and expected in result.stdout, (result.stdout, result.stderr)
                assert "Guest serial tail:" not in result.stdout
                redact_file = project / "redact.txt"
                redact_file.write_text("Failed to connect to the bus\n")
                result = execute(project, "run", "tests/chat.pinball", "--json",
                                 "--unsafe-artifacts", "--qemu-diagnostics", "--redact-file", str(redact_file))
                assert result.returncode == 3 and expected in result.stdout, (result.stdout, result.stderr)
                assert "Guest serial tail:" in result.stdout
                assert "Failed to connect to the bus" not in result.stdout and "[REDACTED]" in result.stdout, result.stdout
            return
        assert run(project, "cold cache")[0] == 4
        before_quota_change = json.loads(execute(project, "cache", "list", "--json", check=True).stdout)
        configuration = project / "pinball.toml"
        configuration.write_text(configuration.read_text().replace("max_cache_gib = 16", "max_cache_gib = 18")
            .replace("timeout_seconds = 90", "timeout_seconds = 100")
            + "max_concurrent = 1\nminimum_free_gib = 5\n")
        created, restored, _ = run(project, "after runner policy changes")
        assert created == 0 and restored == 6
        after_quota_change = json.loads(execute(project, "cache", "list", "--json", check=True).stdout)
        assert before_quota_change == after_quota_change
        stats = json.loads(execute(project, "cache", "stats", "--json", check=True).stdout)
        assert all(item["vm_state_bytes"] > 0 for item in after_quota_change)
        assert stats["accounted_bytes"] == sum(item["accounted_bytes"] for item in after_quota_change)
        assert stats["quota_bytes"] == 18 * 1024**3
        assert stats["remaining_quota_bytes"] == stats["quota_bytes"] - stats["accounted_bytes"]

        configuration.write_text(configuration.read_text().replace("max_concurrent = 1", "max_concurrent = 2"))
        warm = []
        for attempt in range(1 if options.quick else 3):
            created, restored, elapsed = run(project, f"warm cache {attempt + 1}")
            assert created == 0 and restored == 6
            warm.append(elapsed)
        leaf = project / "tests/memory.pinball"
        leaf.write_text(leaf.read_text().replace("Edited memory", "Revised memory"))
        assert run(project, "after a leaf change")[0] == 0
        listing = execute(project, "cache", "list", "--json", check=True)
        inventory = json.loads(listing.stdout)
        assert len(inventory) == 4
        print(f"warm median={statistics.median(warm):.3f}s allocated={sum(item['allocated_bytes'] for item in inventory)} bytes")
        if options.quick and not options.extended:
            return
        execute(project, "cache", "invalidate", "Memory created", "--json", check=True)
        assert run(project, "after invalidating Memory created")[0] == 1
        build = execute(project, "branch", "build", "Memory created", "--json", check=True)
        assert "Restore cached branch Memory created" in build.stdout
        listing = json.loads(execute(project, "cache", "list", "--json", check=True).stdout)
        memory = next(item for item in listing if item["name"] == "Memory created")
        image, = (project / "cache").glob("*/" + memory["key"] + "/disk.qcow2")
        with image.open("r+b") as corrupt:
            corrupt.seek(0)
            corrupt.write(b"broken snapshot")
        assert run(project, "after corrupting Memory created")[0] == 1
        execute(project, "cache", "clear", "--json", check=True)
        assert json.loads(execute(project, "cache", "list", "--json", check=True).stdout) == []
        if options.extended:
            assert run(project, "without persistent caching", "--no-cache")[0] == 4
            assert json.loads(execute(project, "cache", "list", "--json", check=True).stdout) == []
            binary = str(options.binary.resolve())
            concurrent = [subprocess.Popen([binary, "run", "--json", "--root", project,
                "--", "--grep", scenario], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for scenario in ("Edit a memory", "Delete a memory")]
            outputs = [process.communicate(timeout=240) for process in concurrent]
            assert all(process.returncode == 0 for process in concurrent), outputs
            assert sum(out.count("Create snapshot") for out, _ in outputs) == 3, outputs
            print("Concurrent CLI invocations created each of three shared branches once", flush=True)

            revision = project / "app-revision"
            revision.write_text("two")
            # Prepare only the chat branch chain after an application input edit.
            update = execute(project, "run", "tests/chat.pinball", "--json", check=True)
            assert update.stdout.count("Create snapshot") == 2
            execute(project, "cache", "prune", "--json", check=True)
            branch = project / "branches/account.pinball"
            branch.write_text(branch.read_text().replace('expect The saved memory is "Original memory"',
                                                         'expect The saved memory is "Unexpected"'))
            failed = execute(project, "run", "--json")
            events = [json.loads(line) for line in failed.stdout.splitlines()]
            assert failed.returncode == 1 and sum(event.get("status") == "blocked" for event in events) == 3, events
            assert any(event.get("title") == "Seeded chat survives reopening" and event.get("status") == "passed"
                       for event in events), events
            print("An application input edit invalidated the cache, and a failing branch blocked only its descendants", flush=True)


if __name__ == "__main__":
    main()
