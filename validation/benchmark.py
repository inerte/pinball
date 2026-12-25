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

    scenario.write_text('test "Check report"\nexpect No report exists\n')
    # The handwritten scenario uses the same runner, reporting and fixture
    # lifecycle, and asserts the same absence through the filesystem.
    (host/"manual.spec.ts").write_text("""
import { test } from 'pinball-runtime';
import { expect } from '@playwright/test';
import { stat } from 'node:fs/promises';
import { join } from 'node:path';
test('Check report', async ({ pinball }) => {
  await test.step('expect', async () => {
    await test.step('No report exists', async () => {
      const exists = await stat(join(pinball.workDir,'report.txt')).then(
        () => true,
        error => { if (error.code !== 'ENOENT') throw error; return false; }
      );
      expect(exists).toBe(false);
    });
  });
});
""")
    (host/"reporter.ts").write_text("export {Reporter as default} from 'pinball-runtime';\n")
    (host/"playwright.config.ts").write_text("""
import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir:'.', fullyParallel:true, reporter:[['./reporter.ts']],
  projects:[{name:'backend-light',testMatch:'**/manual.spec.ts',use:{colorScheme:'light'}}]
});
""")
    generated = [BIN,"run","tests","--json","--","--workers=1"]
    manual = [ROOT/"node_modules/.bin/playwright","test","--workers=1"]
    env = {"PINBALL_JSON":"1"}
    for command in (generated,manual):
        run(command,host,env)
    results = [[],[]]
    durations = [[],[]]
    for _ in range(SAMPLES):
        for i,command in enumerate((generated,manual)):
            wall,result = run(command,host,env)
            test = next(json.loads(s) for s in result.stdout.splitlines() if s.startswith('{"type":"test"'))
            results[i].append(wall)
            durations[i].append(test["duration_ms"])
    startup = [run(generated+["--list"],host,env)[0] for _ in range(SAMPLES)]
    print(f"\nWarm CLI through Playwright test listing: {sample(startup)} ms.")
    print("\n| Backend scenario | End-to-end ms | Playwright test duration ms |")
    print("| --- | ---: | ---: |")
    for i,name in enumerate(("Generated","Handwritten")):
        print(f"| {name} | {sample(results[i])} | {sample(durations[i])} |")
print("\nReproduce with `cargo build --release --locked` and `python3 validation/benchmark.py`.")
print("Parse timing covers behavioral source. Vocabulary loading and validation are included in full compile time. The fixture is intentionally small, so process startup dominates. Generated code size excludes IR and configuration.")
