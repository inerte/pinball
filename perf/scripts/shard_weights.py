#!/usr/bin/env python3
"""Generate --shard-weights JSON and inspect branch-aware shard balance.

Python 3.9+ compatible; uses only the standard library.

Examples:
  # Extract median per-scenario durations from a perf baseline/batch JSON:
  python3 perf/scripts/shard_weights.py extract perf/runs/.../baseline.json \
      --out /tmp/shard-weights.json

  # Extract from a PINBALL_TRACE_DIR directory:
  python3 perf/scripts/shard_weights.py extract /tmp/pb-trace \
      --out /tmp/shard-weights.json

  # Analyze shard balance for a project via `pinball explain --shard I/N`:
  python3 perf/scripts/shard_weights.py analyze --project /path/to/app/pinball \
      --total 4 --weights /tmp/shard-weights.json
"""
import argparse
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional


def device_slug(name: str) -> str:
    """Match src/devices.rs::device_slug (ASCII alphanumeric runs joined by '-')."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _add_sample(buckets: Dict[str, List[float]], name: str, ms: float) -> None:
    if name and ms > 0:
        buckets.setdefault(name, []).append(float(ms))


def extract_from_report(path: Path, device: Optional[str]) -> Dict[str, int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    runs: List[dict] = []
    if isinstance(data, dict):
        if isinstance(data.get("runs"), list):
            runs.extend(r for r in data["runs"] if isinstance(r, dict))
        if isinstance(data.get("warm_runs"), list):
            runs.extend(r for r in data["warm_runs"] if isinstance(r, dict))
        if not runs and isinstance(data.get("tests"), list):
            runs.append(data)
    if not runs:
        raise ValueError("Unrecognized report format in %s" % path)

    device_filter = device_slug(device) if device else ""
    buckets: Dict[str, List[float]] = {}
    for run in runs:
        per_scenario: Dict[str, float] = {}
        for item in run.get("tests", []):
            if not isinstance(item, dict):
                continue
            env = str(item.get("environment", ""))
            if device_filter and device_filter not in env.lower():
                continue
            title = item.get("title") or item.get("name")
            dur = item.get("duration_ms")
            if isinstance(title, str) and isinstance(dur, (int, float)) and dur > 0:
                per_scenario[title] = per_scenario.get(title, 0.0) + float(dur)
        for title, total_ms in per_scenario.items():
            _add_sample(buckets, title, total_ms)
    return {name: max(1, int(round(statistics.median(vals)))) for name, vals in sorted(buckets.items())}


def extract_from_trace_dir(trace_dir: Path, device: Optional[str]) -> Dict[str, int]:
    device_filter = device_slug(device) if device else ""
    per_worker_test: Dict[str, float] = {}
    for jsonl in sorted(trace_dir.glob("*.jsonl")):
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("name") != "test.total":
                continue
            args = event.get("args") or {}
            title = args.get("test")
            project = str(args.get("project", ""))
            if device_filter and device_filter not in project.lower():
                continue
            dur_us = event.get("dur_us")
            if isinstance(title, str) and isinstance(dur_us, (int, float)) and dur_us > 0:
                per_worker_test[title] = per_worker_test.get(title, 0.0) + float(dur_us) / 1000.0
    return {name: max(1, int(round(ms))) for name, ms in sorted(per_worker_test.items())}


def extract_weights(source: Path, device: Optional[str]) -> Dict[str, int]:
    if source.is_dir():
        return extract_from_trace_dir(source, device)
    return extract_from_report(source, device)


def analyze_shards(
    cli: Path,
    project: Path,
    total: int,
    device: Optional[str],
    weights_path: Optional[Path],
) -> dict:
    weights: Dict[str, int] = {}
    if weights_path is not None:
        weights = json.loads(weights_path.read_text(encoding="utf-8"))

    shard_tests_list: List[List[dict]] = []
    for idx in range(1, total + 1):
        cmd = [str(cli), "explain", "--root", str(project), "--shard", "%d/%d" % (idx, total)]
        if device:
            cmd += ["--device", device]
        if weights_path is not None:
            cmd += ["--shard-weights", str(weights_path)]
        out = subprocess.check_output(cmd, text=True)
        ir = json.loads(out)
        shard_tests_list.append(ir.get("tests", []))

    def env_count(test: dict) -> int:
        return max(1, len(test.get("environments") or []))

    fallback_per_env = 1
    if weights:
        samples = [
            max(1, int(weights[t["name"]]) // env_count(t))
            for tests in shard_tests_list
            for t in tests
            if t.get("name") in weights
        ]
        if not samples:
            samples = [int(v) for v in weights.values()]
        if samples:
            samples.sort()
            fallback_per_env = max(1, samples[len(samples) // 2])

    shards = []
    unique_branches = set()
    unique_branch_devices = set()
    for idx, tests in enumerate(shard_tests_list, start=1):
        branches = {a for t in tests for a in t.get("ancestors", [])}
        bds = {
            (a, str(e.get("device", "")))
            for t in tests
            for a in t.get("ancestors", [])
            for e in t.get("environments", [])
        }
        unique_branches.update(branches)
        unique_branch_devices.update(bds)
        execs = sum(len(t.get("environments", [])) for t in tests)
        if weights:
            est_ms: Optional[int] = sum(
                int(weights[t["name"]])
                if t.get("name") in weights
                else fallback_per_env * env_count(t)
                for t in tests
            )
        else:
            est_ms = None
        shards.append({
            "shard": "%d/%d" % (idx, total),
            "scenarios": len(tests),
            "executions": execs,
            "branches": len(branches),
            "branch_device_snapshots": len(bds),
            "weight_ms": est_ms,
        })

    b_sum = sum(s["branches"] for s in shards)
    bd_sum = sum(s["branch_device_snapshots"] for s in shards)
    summary = {
        "total_shards": total,
        "unique_branches": len(unique_branches),
        "sum_shard_branches": b_sum,
        "branch_duplication_ratio": round(b_sum / len(unique_branches), 2) if unique_branches else 1.0,
        "unique_branch_device_snapshots": len(unique_branch_devices),
        "sum_shard_branch_device_snapshots": bd_sum,
        "snapshot_duplication_ratio": (
            round(bd_sum / len(unique_branch_devices), 2) if unique_branch_devices else 1.0
        ),
        "shards": shards,
    }
    if weights:
        loads = [s["weight_ms"] or 0 for s in shards]
        mean_load = statistics.mean(loads) if loads else 0.0
        summary["weight_imbalance_ratio"] = round(max(loads) / mean_load, 3) if mean_load > 0 else 1.0
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract", help="Extract scenario duration weights (ms) as JSON")
    p_ext.add_argument("source", type=Path, help="Report JSON or PINBALL_TRACE_DIR directory")
    p_ext.add_argument("--device", default=None, help="Optional device filter (e.g. 'Desktop Chrome')")
    p_ext.add_argument("--out", type=Path, default=None, help="Output JSON path (stdout if omitted)")

    p_an = sub.add_parser("analyze", help="Inspect shard balance using `pinball explain --shard`")
    p_an.add_argument("--cli", type=Path, default=Path("target/release/pinball"))
    p_an.add_argument("--project", type=Path, required=True)
    p_an.add_argument("--total", type=int, required=True)
    p_an.add_argument("--device", default=None)
    p_an.add_argument("--weights", type=Path, default=None)

    args = parser.parse_args()
    if args.cmd == "extract":
        weights = extract_weights(args.source, args.device)
        if not weights:
            sys.stderr.write("No scenario durations found in %s\n" % args.source)
            return 1
        text = json.dumps(weights, indent=2, sort_keys=True) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        return 0

    summary = analyze_shards(args.cli, args.project, args.total, args.device, args.weights)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
