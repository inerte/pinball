"""Validate public CLI paths, isolated negative inputs, and packaged adoption."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("PINBALL_BIN", ROOT / "target/debug/pinball")).resolve()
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
backend = results(run(tasks, "run", "--json", env={"PLAYWRIGHT_BROWSERS_PATH": "/nonexistent-pinball-browsers"}))
assert sum(event.get("status") == "passed" and event["type"] == "test" for event in backend) == 2
bank = results(run(banking, "run", "--json"))
assert {item["environment"] for item in bank if item.get("title") == "Transfer $25"} == {
    "chromium-light", "chromium-dark", "firefox-light", "firefox-dark"
}
assert len([event for event in bank if event["type"] == "test"]) == 5
defect = run(banking, "run", code=1, env={"BANKING_DEFECT": "1", "PINBALL_UNSAFE_ARTIFACTS": "1"})
for text in ("display-balance", "Expected equals 7500", 'Observed "$74.00"', "tests/transfer.pinball:", "semantics/banking.toml:", "trace.zip", ".png"):
    assert text in defect, defect

with tempfile.TemporaryDirectory(prefix="pinball-validation-") as scratch:
    scratch = Path(scratch)
    mismatch = scratch / "actor.pinball"
    mismatch.write_text('test "Wrong sender"\nsetup\n  Alice has a balance of $100\n  Bob has a balance of $0\n  Alice is signed in\ndo Alice opens the application\ndo Alice opens Transfer\ndo Bob sends $25 to Alice\n')
    rejected = results(run(banking, "run", str(mismatch), "--json", code=1))[0]
    assert "authenticated" in rejected["errors"][0], rejected
    assert "browser.fill" not in json.dumps(rejected["steps"])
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

    subprocess.check_output(["pnpm", "pack", "--pack-destination", str(scratch)], cwd=ROOT / "runtime", text=True)
    archive = next(scratch.glob("*.tgz"))
    host = scratch / "host"
    host.mkdir()
    run(host, "init", "--runtime", str(archive))
    subprocess.run(["pnpm", "install"], cwd=host, check=True, capture_output=True)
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
