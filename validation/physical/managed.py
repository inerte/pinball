"""Run the branching example in the Pinball-managed Linux guest."""
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]


def run_suite(project, label):
    started = time.monotonic()
    result = subprocess.run(
        [ROOT / "target/debug/pinball", "run", "--root", project, "--json", "--", "--workers=2"],
        text=True, capture_output=True,
    )
    elapsed = time.monotonic() - started
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    cases = [event for event in map(json.loads, result.stdout.splitlines()) if event.get("type") == "test"]
    assert len(cases) == 6 and all(case["status"] == "passed" for case in cases), cases
    steps = [step["title"] for case in cases for step in case["steps"]]
    created = sum(step.startswith("Create snapshot") for step in steps)
    restored = sum(step.startswith("Restore cached branch") for step in steps)
    print(f"managed {label}: {elapsed:.2f}s (created={created}, restored={restored}, tests={len(cases)})", flush=True)
    return created, restored, elapsed


def main():
    scratch = ROOT / ".pinball"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="managed-example-") as directory:
        project = Path(directory)
        example = ROOT / "examples" / "branching"
        for folder in ("branches", "semantics", "tests"):
            shutil.copytree(example / folder, project / folder)
        (project / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
        payload = project / "payload"
        payload.mkdir()
        shutil.copyfile(example / "app.mjs", payload / "app.mjs")
        (payload / "provision").write_text("apt-get -o Dpkg::Use-Pty=0 install -y --no-install-recommends chromium nodejs\n")
        (payload / "start").write_text(
            "exec node --input-type=module -e 'import {start} from \"./app.mjs\"; "
            "await start({host: \"0.0.0.0\", port: 8080})'\n"
        )
        bundle = project / "app.tar"
        with tarfile.open(bundle, "w") as archive:
            for file in sorted(payload.iterdir()):
                archive.add(file, arcname=file.name)
        subprocess.run(
            ["python3", ROOT / "runtime/managed_guest.py", "--payload", bundle, "--output", project / "guest"],
            check=True,
        )
        (project / "pinball.toml").write_text(
            '[environment]\nprovider = "qemu"\n'
            '[matrix]\ndevice = ["Desktop Chrome"]\n'
            '[environment.qemu]\nmanaged_image = "guest"\nready_path = "/health"\n'
            'fingerprint_inputs = ["payload"]\ncache = "cache"\nmax_cache_gib = 12\n'
        )
        created, _, _ = run_suite(project, "cold")
        assert created == 4, f"Expected 4 snapshots created on cold run, got {created}"
        created, restored, _ = run_suite(project, "warm")
        assert created == 0 and restored == 6, f"Expected 0 created / 6 restored on warm run, got {created}/{restored}"
        print("Managed branching example passed cold and warm runs with external QEMU snapshots")


if __name__ == "__main__":
    main()
