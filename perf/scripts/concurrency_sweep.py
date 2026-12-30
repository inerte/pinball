#!/usr/bin/env python3
"""Concurrency scaling sweep (max_concurrent = 1,2,3,4,5,6,8[,10,12]) reusing warm Emilia cache."""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline  # noqa: E402

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_CLI = PINBALL_ROOT / "target" / "release" / "pinball"
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "concurrency_sweep.json"


def set_max_concurrent(toml_text, value):
    new_text, count = re.subn(r"(max_concurrent\s*=\s*)\d+", r"\g<1>%d" % value, toml_text)
    if count != 1:
        raise RuntimeError("Expected 1 max_concurrent line, found %d" % count)
    return new_text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6, 8])
    parser.add_argument("--auto-extend", action="store_true", default=True)
    args = parser.parse_args()

    toml_path = args.emilia_root / "pinball.toml"
    original_toml = toml_path.read_text()
    results = []
    worker_list = list(args.workers)
    idx = 0
    try:
        while idx < len(worker_list):
            w = worker_list[idx]
            idx += 1
            toml_path.write_text(set_max_concurrent(original_toml, w))
            print("\n=== Sweep max_concurrent=%d ===" % w, flush=True)
            res = baseline.run_suite(args.cli, args.emilia_root, "workers-%d" % w, trace_dir=None)
            res["max_concurrent"] = w
            results.append(res)
            if args.auto_extend and w == 8:
                ok = res["exit_code"] == 0 and res["by_status"].get("passed", 0) == res["total_runs"]
                low_swap = res["host_metrics"]["swap_delta_mib"] < 256
                prev_best = min(r["wall_s"] for r in results[:-1]) if len(results) > 1 else res["wall_s"]
                if ok and low_swap and res["wall_s"] <= prev_best * 1.05:
                    print("w=8 healthy & competitive (%.2fs vs prev best %.2fs, swap delta %.1f MiB); extending to 10" % (res["wall_s"], prev_best, res["host_metrics"]["swap_delta_mib"]), flush=True)
                    worker_list.append(10)
            if args.auto_extend and w == 10:
                ok = res["exit_code"] == 0 and res["by_status"].get("passed", 0) == res["total_runs"]
                low_swap = res["host_metrics"]["swap_delta_mib"] < 256
                prev_w8 = next((r["wall_s"] for r in results if r["max_concurrent"] == 8), res["wall_s"])
                if ok and low_swap and res["wall_s"] < prev_w8:
                    print("w=10 improved over w=8 (%.2fs < %.2fs); extending to 12" % (res["wall_s"], prev_w8), flush=True)
                    worker_list.append(12)
            # Save incrementally
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps({"results": results}, indent=2))
    finally:
        toml_path.write_text(original_toml)
        print("Restored original %s" % toml_path, flush=True)

    print("\n=== Summary ===")
    print("%-8s %8s %8s %8s %8s %10s %10s %10s %10s" % ("workers", "wall_s", "tests/s", "med_ms", "p95_ms", "cpu_med%", "rss_maxMB", "swap_dMB", "status"))
    for r in results:
        hm = r["host_metrics"]
        print("%-8d %8.2f %8.2f %8.0f %8.0f %10.1f %10.0f %10.1f %10s" % (
            r["max_concurrent"],
            r["wall_s"],
            r["tests_per_sec"],
            r["test_duration_ms"].get("median") or 0,
            r["test_duration_ms"].get("p95") or 0,
            hm["total_tracked_cpu_pct"].get("median") or 0,
            hm["qemu_rss_mib"].get("max") or 0,
            hm["swap_delta_mib"],
            "%d/%d" % (r["by_status"].get("passed", 0), r["total_runs"]),
        ))


if __name__ == "__main__":
    main()
