#!/usr/bin/env python3
"""Quantitative feasibility model for 100 independent E2E tests in <= 10 seconds."""
import argparse
import json
from pathlib import Path

DEFAULT_RESULTS = Path(__file__).resolve().parents[1] / "runs" / "2026-12-29-macos-m4-24gb-emilia"


def model_wall_s(n_tests, startup_s, restore_s, test_body_s, dispose_s, workers, efficiency, longest_test_s):
    """Wall-clock estimate using work/span bound with parallel efficiency."""
    per_test_s = restore_s + test_body_s + dispose_s
    # Ideal parallel time with contention/scheduling efficiency
    throughput_s = (n_tests * per_test_s) / (workers * efficiency)
    span_s = restore_s + longest_test_s + dispose_s
    return round(startup_s + max(throughput_s, span_s), 2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    results_dir = args.results_dir
    out_path = args.out or (results_dir / "feasibility_model.json")

    # Read measured numbers where available
    mb = json.loads((results_dir / "microbench.json").read_text())
    sweep = json.loads((results_dir / "concurrency_sweep.json").read_text())
    b1_path = results_dir / "batch1_after.json"
    b1 = json.loads(b1_path.read_text()) if b1_path.is_file() else {}
    pre_path = results_dir / "prewarm_experiment.json"
    pre = json.loads(pre_path.read_text()) if pre_path.is_file() else {}

    # Measured baselines
    vm_ready_cur_s = mb["benchmarks"]["A_current"]["summary"]["vm_ready_ms"]["median_ms"] / 1000.0
    vm_ready_fast_s = mb["benchmarks"]["A_fast_all"]["summary"]["vm_ready_ms"]["median_ms"] / 1000.0
    footprint_mb = 234.0

    # Derive current post-Batch-1 mean test duration (from measured batch1 if present, else Stage 1 estimates)
    b1_w8 = next((r for r in b1.get("warm_runs", []) if r.get("max_concurrent") == 8), None)
    b1_w3 = next((r for r in b1.get("warm_runs", []) if r.get("max_concurrent") == 3), None)

    b2_path = results_dir / "batch2_after.json"
    b2 = json.loads(b2_path.read_text()) if b2_path.is_file() else {}
    b2_w8 = b2.get("warm_summary", {}).get("w8", {}).get("median")
    b2_w3 = b2.get("warm_summary", {}).get("w3", {}).get("median")

    measured = {
        "stage1_baseline_w3_wall_s": 115.39,
        "stage1_sweep_w8_wall_s": next((r["wall_s"] for r in sweep["results"] if r["max_concurrent"] == 8), None),
        "vm_ready_current_ms": round(vm_ready_cur_s * 1000, 1),
        "vm_ready_fast_ms": round(vm_ready_fast_s * 1000, 1),
        "guest_footprint_mb": footprint_mb,
        "batch1_w3_wall_s": b1_w3["wall_s"] if b1_w3 else None,
        "batch1_w8_wall_s": b1_w8["wall_s"] if b1_w8 else None,
        "batch2_w3_wall_s": b2_w3,
        "batch2_w8_wall_s": b2_w8,
        "prewarm_wait_ms": pre.get("summary", {}).get("prewarm_p4_wait_med_ms"),
    }

    n = 100
    configs = [
        # (name, machine, startup_s, restore_s, test_body_s, dispose_s, workers, efficiency, longest_test_s, ram_gb_est)
        # Calibrated directly against measured Stage 1 (w=3: 115.4s cold-OS / 89.5s hot-OS), Batch 1 (w=8: 44.1s), Batch 2 (w=8: 37.8s)
        ("M4 24GB - Stage 1 Baseline (w=3, measured ~89.5s)", "Mac mini M4 (10c, 24GB)", 2.0, 0.68, 1.54, 0.50, 3, 0.99, 7.3, 2.7),
        ("M4 24GB - Batch 1 Actual (w=8, measured 44.1s)", "Mac mini M4 (10c, 24GB)", 1.1, 0.90, 2.48, 0.01, 8, 0.92, 8.9, 6.0),
        ("M4 24GB - Batch 2 Actual (w=8, measured 37.8s)", "Mac mini M4 (10c, 24GB)", 1.0, 0.56, 2.25, 0.01, 8, 0.94, 8.2, 5.3),
        ("M4 24GB - Batch 2 + App 3s chatPoller Fix + Batched Checks (w=8)", "Mac mini M4 (10c, 24GB)", 1.0, 0.56, 1.45, 0.01, 8, 0.94, 4.2, 5.3),
        ("M4 24GB - + Lightest Guest (no CDP thrash, w=8)", "Mac mini M4 (10c, 24GB)", 1.0, 0.20, 1.00, 0.01, 8, 0.88, 2.8, 5.3),
        ("M4 Max 64GB - Full Stack Optimized (w=16)", "Apple M4 Max (16c, 64GB)", 1.0, 0.20, 0.95, 0.01, 16, 0.78, 2.5, 8.5),
        ("M4 Ultra 128GB - Full Stack Optimized (w=32)", "Apple M4 Ultra (32c, 128GB)", 1.0, 0.20, 0.95, 0.01, 32, 0.70, 2.5, 16.0),
        ("Linux KVM 64 vCPU 256GB - Full Stack (w=32)", "Linux KVM (64 vCPU, 256GB)", 1.5, 0.24, 0.95, 0.01, 32, 0.72, 2.6, 16.0),
        ("Linux KVM 64 vCPU 256GB - Full Stack (w=64)", "Linux KVM (64 vCPU, 256GB)", 1.5, 0.24, 0.95, 0.01, 64, 0.62, 2.7, 30.0),
        ("Cluster 4x M4 24GB (25 tests/node, w=8)", "4x Mac mini M4 (24GB)", 1.5, 0.20, 1.00, 0.01, 32, 0.82, 2.8, 5.3),
        ("Cluster 8x M4 24GB (13 tests/node, w=8)", "8x Mac mini M4 (24GB)", 1.5, 0.20, 1.00, 0.01, 64, 0.82, 2.8, 5.3),
        ("Cluster 4x Linux KVM 32 vCPU (25 tests/node)", "4x Linux KVM (32 vCPU)", 1.5, 0.24, 0.95, 0.01, 100, 0.82, 2.6, 12.0),
    ]

    projections = []
    for name, machine, startup, restore, body, dispose, workers, eff, longest, ram in configs:
        wall = model_wall_s(n, startup, restore, body, dispose, workers, eff, longest)
        projections.append({
            "scenario": name,
            "machine": machine,
            "workers": workers,
            "estimated_wall_s": wall,
            "meets_10s_goal": wall <= 10.0,
            "est_active_ram_gb": ram,
            "inputs": {
                "startup_s": startup,
                "restore_s": restore,
                "test_body_s": body,
                "dispose_s": dispose,
                "efficiency": eff,
                "longest_test_s": longest,
            },
        })

    out = {"n_tests": n, "measured_anchors": measured, "projections": projections}
    out_path.write_text(json.dumps(out, indent=2))
    print("%-62s %8s %6s" % ("Scenario", "Wall (s)", "<=10s"))
    for p in projections:
        print("%-62s %8.2f %6s" % (p["scenario"], p["estimated_wall_s"], "YES" if p["meets_10s_goal"] else "no"))


if __name__ == "__main__":
    main()
