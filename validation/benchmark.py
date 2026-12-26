"""Measure a release CLI and compare Playwright cases with identical outcomes."""
from pathlib import Path
import argparse
import json
import math
import os
import platform
import re
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/pinball"
parser = argparse.ArgumentParser()
parser.add_argument("--samples", type=int, default=7)
SAMPLES = parser.parse_args().samples
if SAMPLES < 1:
    parser.error("--samples must be positive")


def sample(values):
    return f"{statistics.median(values):.3f} / {sorted(values)[math.ceil(len(values) * .95)-1]:.3f}"


def run(command, directory, extra=None):
    started = time.perf_counter()
    result = subprocess.run(command, cwd=directory, env=os.environ | (extra or {}),
                            check=True, capture_output=True, text=True)
    return (time.perf_counter()-started)*1000, result


print("# Pinball benchmark")
print()
print(f"Host {platform.platform()}, {platform.machine()}, {os.cpu_count()} logical CPUs.")
for command in (["node", "--version"], ["pnpm", "--version"], ["pnpm","exec","playwright","--version"]):
    print(subprocess.check_output(command,cwd=ROOT,text=True).strip() + ".")
print(f"Each cell reports median / p95 from {SAMPLES} samples in milliseconds.")
with tempfile.TemporaryDirectory(prefix="pinball-benchmark-") as path:
    host = Path(path)
    run([BIN,"init"],host)
    (host/"node_modules").symlink_to(ROOT/"node_modules",target_is_directory=True)
    (host/"semantics/vocabulary.toml").write_text(
        '[[operation]]\nid="empty"\nkind="observation"\nphrase="No report exists"\n'
        'read={op="fs.exists",path="report.txt"}\ncompare={equals=false}\n')
    scenario = host/"tests/bench.pinball"
    print("\n| Scenarios | Parse ms | Resolve ms | Full compile ms | TypeScript bytes |")
    print("| ---: | ---: | ---: | ---: | ---: |")
    for count in (10,100,1000):
        scenario.write_text(''.join(f'test "Check {i}"\nexpect No report exists\n\n' for i in range(count)))
        timings = [[],[],[]]
        for _ in range(SAMPLES):
            manifest = host/".pinball/compiled/manifest.json"
            manifest.unlink(missing_ok=True)
            elapsed,result = run([BIN,"compile","tests","--timings"],host)
            a,b = map(int,re.search(r"parse_us=(\d+) resolve_us=(\d+)",result.stderr).groups())
            for data,value in zip(timings,[a/1000,b/1000,elapsed]):
                data.append(value)
        size = sum(p.stat().st_size for p in (host/".pinball/compiled").glob("*.spec.ts"))
        print("| " + " | ".join([str(count),*(sample(data) for data in timings),str(size)]) + " |")

print("\nReproduce with `cargo build --release --locked` and `python3 validation/benchmark.py`.")
print("Parse timing covers behavioral source. Vocabulary loading and validation are included in full compile time. Generated code size excludes IR and configuration.")
