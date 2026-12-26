"""Run the branching example in the Pinball-managed Linux guest."""
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]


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
            'fingerprint_inputs = ["payload"]\n'
        )
        result = subprocess.run(
            [ROOT / "target/debug/pinball", "run", "tests/chat.pinball", "--root", project,
             "--no-cache", "--json"],
            text=True, capture_output=True,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        cases = [event for event in map(json.loads, result.stdout.splitlines()) if event.get("type") == "test"]
        assert len(cases) == 1 and cases[0]["status"] == "passed", cases
        assert any(step["title"].startswith("Create snapshot") for step in cases[0]["steps"]), cases
        print("Managed branching example passed with a real QEMU snapshot")


if __name__ == "__main__":
    main()
