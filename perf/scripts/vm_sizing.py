#!/usr/bin/env python3
"""Smaller guest RAM / vCPU sizing experiment in an isolated temporary cache."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline  # noqa: E402

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_CLI = PINBALL_ROOT / "target" / "release" / "pinball"
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "vm_sizing.json"
SUBSET_TESTS = [
    "tests/chat.pinball",
    "tests/navigation.pinball",
    "tests/photos.pinball",
    "tests/connections.pinball",
]


def patch_toml(text, memory_mib, cpus, max_concurrent, cache_dir):
    out = re.sub(r"(memory_mib\s*=\s*)\d+", r"\g<1>%d" % memory_mib, text)
    if re.search(r"cpus\s*=\s*\d+", out):
        out = re.sub(r"(cpus\s*=\s*)\d+", r"\g<1>%d" % cpus, out)
    else:
        out = re.sub(r"(memory_mib\s*=\s*\d+)", r"\1\ncpus = %d" % cpus, out)
    out = re.sub(r"(max_concurrent\s*=\s*)\d+", r"\g<1>%d" % max_concurrent, out)
    out = re.sub(r'(cache\s*=\s*)"[^"]*"', r'\1"%s"' % cache_dir, out)
    return out


def run_subset(cli, emilia_root, test_file, label):
    sampler = baseline.HostSampler(interval=0.5)
    sampler.start()
    t0 = time.monotonic()
    res = subprocess.run(
        [str(cli), "run", test_file, "--root", str(emilia_root), "--device", "Desktop Chrome", "--json"],
        text=True,
        capture_output=True,
        check=False,
    )
    wall_s = time.monotonic() - t0
    hm = sampler.stop()
    tests = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "test":
            tests.append({"title": ev.get("title"), "status": ev.get("status"), "duration_ms": ev.get("duration_ms")})
    passed = sum(1 for t in tests if t["status"] == "passed")
    return {
        "label": label,
        "test_file": test_file,
        "exit_code": res.returncode,
        "wall_s": round(wall_s, 3),
        "passed": passed,
        "total": len(tests),
        "host_metrics": hm,
        "stderr_tail": res.stderr[-800:] if res.returncode != 0 else "",
    }


def run_all_subset(cli, emilia_root, label):
    # Run the 4 subset files via one temp-less loop or combined?
    # Running sequentially per file is accurate for cold build; for warm concurrency
    # we run all 4 in parallel processes? No, Pinball tests inside one file run in parallel.
    # To test concurrency across files, run all 4 with a single `pinball run --test` OR invoke in parallel.
    # Actually `pinball run --root ... --device "Desktop Chrome" --test ...` only accepts one filter.
    # Easiest: run the 4 files sequentially to build snapshots, then measure each file & report totals,
    # AND launch all 4 files concurrently? No, `connections.pinball` builds `Family memories ready` + `Connections extracted`.
    # Instead, let's pass a regex? Wait: `--test` is substring match. So run each file cleanly AND also
    # measure cache stats (ram.bin allocated blocks, disk.qcow2 size).
    t0 = time.monotonic()
    sampler = baseline.HostSampler(interval=0.5)
    sampler.start()
    sub = []
    for tf in SUBSET_TESTS:
        r = run_subset(cli, emilia_root, tf, "%s:%s" % (label, Path(tf).stem))
        sub.append(r)
    wall_s = time.monotonic() - t0
    hm = sampler.stop()
    total_tests = sum(r["total"] for r in sub)
    passed_tests = sum(r["passed"] for r in sub)
    return {
        "label": label,
        "total_wall_s": round(wall_s, 3),
        "passed": passed_tests,
        "total": total_tests,
        "all_ok": all(r["exit_code"] == 0 and r["passed"] == r["total"] for r in sub),
        "qemu_rss_max_mib": hm["qemu_rss_mib"].get("max"),
        "swap_delta_mib": hm["swap_delta_mib"],
        "files": sub,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cache-dir", type=Path, default=Path("/tmp/pinball-smallvm-cache"))
    args = parser.parse_args()

    configs = [
        (2048, 2),
        (1536, 2),
        (1024, 2),
        (1024, 1),
    ]
    toml_path = args.emilia_root / "pinball.toml"
    original = toml_path.read_text()
    results = []
    try:
        for mem, cpus in configs:
            if args.cache_dir.exists():
                shutil.rmtree(args.cache_dir)
            args.cache_dir.mkdir(parents=True, exist_ok=True)
            cfg_label = "mem%d-cpu%d" % (mem, cpus)
            print("\n=== Config %s ===" % cfg_label, flush=True)
            entry = {"memory_mib": mem, "cpus": cpus}

            toml_path.write_text(patch_toml(original, mem, cpus, 4, str(args.cache_dir)))
            cold = run_all_subset(args.cli, args.emilia_root, cfg_label + "-c4-cold")
            entry["cold_c4"] = cold
            print("  cold c4: wall=%.2fs %d/%d rss_max=%sMiB swap_d=%sMiB" % (
                cold["total_wall_s"], cold["passed"], cold["total"], cold["qemu_rss_max_mib"], cold["swap_delta_mib"]
            ), flush=True)

            if cold["all_ok"]:
                # Snapshot stats
                stats = json.loads(subprocess.check_output(
                    [str(args.cli), "cache", "stats", "--root", str(args.emilia_root)], text=True
                ))
                entry["cache_stats"] = stats
                # Warm at c=4
                w4 = run_all_subset(args.cli, args.emilia_root, cfg_label + "-c4-warm")
                entry["warm_c4"] = w4
                print("  warm c4: wall=%.2fs %d/%d rss_max=%sMiB swap_d=%sMiB" % (
                    w4["total_wall_s"], w4["passed"], w4["total"], w4["qemu_rss_max_mib"], w4["swap_delta_mib"]
                ), flush=True)
                # Warm at c=8
                toml_path.write_text(patch_toml(original, mem, cpus, 8, str(args.cache_dir)))
                w8 = run_all_subset(args.cli, args.emilia_root, cfg_label + "-c8-warm")
                entry["warm_c8"] = w8
                print("  warm c8: wall=%.2fs %d/%d rss_max=%sMiB swap_d=%sMiB" % (
                    w8["total_wall_s"], w8["passed"], w8["total"], w8["qemu_rss_max_mib"], w8["swap_delta_mib"]
                ), flush=True)
            elif mem == 1024 and cpus == 2:
                configs.append((1536, 1))

            results.append(entry)
            if args.cache_dir.exists():
                shutil.rmtree(args.cache_dir)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps({"subset": SUBSET_TESTS, "results": results}, indent=2))
    finally:
        toml_path.write_text(original)
        if args.cache_dir.exists():
            shutil.rmtree(args.cache_dir)
        print("Restored %s and cleaned %s" % (toml_path, args.cache_dir), flush=True)


if __name__ == "__main__":
    main()
