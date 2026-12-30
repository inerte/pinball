#!/usr/bin/env python3
"""Simulate Pinball scheduling strategies on trace/run JSON data (Python 3.9+)."""
import argparse
import heapq
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RESULTS = PINBALL_ROOT / "perf" / "runs" / "2026-12-29-macos-m4-24gb-emilia"


def parse_scenarios(project_root):
    scenarios = []
    for base_name in ("branches", "tests"):
        base = project_root / base_name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.pinball")):
            text = path.read_text()
            cur = None
            section = None
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if raw_line.startswith('test "') or raw_line.startswith('branch "'):
                    if cur:
                        scenarios.append(cur)
                    kind = "branch" if raw_line.startswith("branch ") else "test"
                    match = re.match(r'(?:test|branch)\s+"([^"]+)"', raw_line)
                    cur = {
                        "kind": kind,
                        "name": match.group(1) if match else line,
                        "file": str(path.relative_to(project_root)),
                        "from": None,
                        "steps": [],
                    }
                    section = None
                elif cur is not None and line.startswith('from "'):
                    match = re.match(r'from\s+"([^"]+)"', line)
                    cur["from"] = match.group(1) if match else None
                elif cur is not None and line in ("setup", "expect", "remember"):
                    section = line
                elif cur is not None and (line.startswith("do ") or line.startswith("state ")):
                    cur["steps"].append(line)
                    section = None
                elif cur is not None and section is None and not line.startswith("matrix") and not raw_line.startswith("  "):
                    cur["steps"].append(line)
            if cur:
                scenarios.append(cur)
    return scenarios


def pearson(xs, ys):
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    return num / (dx * dy) if dx and dy else 0.0


def simulate_list_schedule(jobs, workers):
    """Return (makespan_ms, tail_waste_ms) for FIFO dispatch across `workers` slots."""
    if not jobs:
        return 0.0, 0.0
    heap = [0.0 for _ in range(workers)]
    heapq.heapify(heap)
    makespan = 0.0
    total_work = 0.0
    for dur_ms, _proj, _title in jobs:
        start = heapq.heappop(heap)
        end = start + dur_ms
        heapq.heappush(heap, end)
        if end > makespan:
            makespan = end
        total_work += dur_ms
    return makespan, makespan - (total_work / workers)


def build_meta(project_root):
    if not project_root or not project_root.is_dir():
        return {}, {}
    scenarios = parse_scenarios(project_root)
    branches = {s["name"]: s for s in scenarios if s["kind"] == "branch"}
    meta = {}
    idx = 0
    for s in scenarios:
        if s["kind"] != "test":
            continue
        anc = []
        cur = s["from"]
        while cur and cur in branches:
            anc.append(cur)
            cur = branches[cur]["from"]
        anc.reverse()
        meta[s["name"]] = {
            "order": idx,
            "file": s["file"],
            "parent": s["from"],
            "depth": len(anc),
            "steps": len(s["steps"]),
            "is_chat": any("I send the chat message" in st for st in s["steps"]),
        }
        idx += 1
    return meta, branches


def evaluate_run(label, run_obj, workers, meta, hist_map):
    tests = run_obj["tests"]
    projects = sorted({t["environment"] for t in tests})
    total_dur = sum(t["duration_ms"] for t in tests)
    max_dur = max(t["duration_ms"] for t in tests)
    lower_bound = max(total_dur / workers, max_dur)

    has_decl_order = bool(meta) and all(t["title"] in meta for t in tests)

    proj_lpt = []
    for p in projects:
        pt = sorted(
            [t for t in tests if t["environment"] == p],
            key=lambda t: (-hist_map.get((p, t["title"]), 0), t["title"]),
        )
        proj_lpt.extend((t["duration_ms"], p, t["title"]) for t in pt)

    glob_lpt = [
        (t["duration_ms"], t["environment"], t["title"])
        for t in sorted(
            tests,
            key=lambda t: (-hist_map.get((t["environment"], t["title"]), 0), t["environment"], t["title"]),
        )
    ]

    all_jobs = [(t["duration_ms"], t["environment"], t["title"]) for t in tests]
    opt_lpt = sorted(all_jobs, key=lambda j: (-j[0], j[1], j[2]))
    spt = list(reversed(proj_lpt))

    if has_decl_order:
        def lex_key(t):
            order = meta[t["title"]]["order"]
            return (t["environment"], "case-%d.spec.ts" % order, t["title"])

        def padded_key(t):
            order = meta[t["title"]]["order"]
            return (t["environment"], order, t["title"])

        cur_jobs = [(t["duration_ms"], t["environment"], t["title"]) for t in sorted(tests, key=lex_key)]
        pad_jobs = [(t["duration_ms"], t["environment"], t["title"]) for t in sorted(tests, key=padded_key)]
        ms_cur, tw_cur = simulate_list_schedule(cur_jobs, workers)
        ms_pad, _ = simulate_list_schedule(pad_jobs, workers)
    else:
        ms_cur = tw_cur = ms_pad = None

    ms_plpt, tw_plpt = simulate_list_schedule(proj_lpt, workers)
    ms_glpt, tw_glpt = simulate_list_schedule(glob_lpt, workers)
    ms_opt, _ = simulate_list_schedule(opt_lpt, workers)
    ms_spt, _ = simulate_list_schedule(spt, workers)

    return {
        "label": label,
        "workers": workers,
        "has_decl_order": has_decl_order,
        "measured_wall_s": round(run_obj["wall_s"], 3),
        "sum_dur_s": round(total_dur / 1000.0, 3),
        "lower_bound_s": round(lower_bound / 1000.0, 3),
        "current_lex_s": round(ms_cur / 1000.0, 3) if ms_cur is not None else None,
        "current_lex_waste_s": round(tw_cur / 1000.0, 3) if tw_cur is not None else None,
        "padded_decl_s": round(ms_pad / 1000.0, 3) if ms_pad is not None else None,
        "hist_proj_lpt_s": round(ms_plpt / 1000.0, 3),
        "hist_proj_lpt_waste_s": round(tw_plpt / 1000.0, 3),
        "hist_glob_lpt_s": round(ms_glpt / 1000.0, 3),
        "hist_glob_lpt_waste_s": round(tw_glpt / 1000.0, 3),
        "oracle_glob_lpt_s": round(ms_opt / 1000.0, 3),
        "worst_spt_s": round(ms_spt / 1000.0, 3),
        "delta_proj_lpt_s": round((ms_plpt - ms_cur) / 1000.0, 3) if ms_cur is not None else None,
        "delta_glob_lpt_s": round((ms_glpt - ms_cur) / 1000.0, 3) if ms_cur is not None else None,
        "delta_glob_lpt_pct": round((ms_glpt - ms_cur) / ms_cur * 100.0, 2) if ms_cur else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--project", type=Path, default=None, help="Optional Pinball project root for declaration order/metadata")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    b2 = json.loads((args.results_dir / "batch2_after.json").read_text())
    meta, _branches = build_meta(args.project)

    w3_runs = [r for r in b2["warm_runs"] if r["max_concurrent"] == 3]
    w6_runs = [r for r in b2["warm_runs"] if r["max_concurrent"] == 6]
    w8_runs = [r for r in b2["warm_runs"] if r["max_concurrent"] == 8]

    def hist_from(run_obj):
        return {(t["environment"], t["title"]): t["duration_ms"] for t in run_obj["tests"]}

    keys = sorted(hist_from(w8_runs[0]).keys())
    correlations = {
        "w8_r1_vs_r2": round(pearson([hist_from(w8_runs[0])[k] for k in keys], [hist_from(w8_runs[1])[k] for k in keys]), 4),
        "w8_r1_vs_r3": round(pearson([hist_from(w8_runs[0])[k] for k in keys], [hist_from(w8_runs[2])[k] for k in keys]), 4),
        "w8_r2_vs_r3": round(pearson([hist_from(w8_runs[1])[k] for k in keys], [hist_from(w8_runs[2])[k] for k in keys]), 4),
        "w3_r1_vs_w8_r1": round(pearson([hist_from(w3_runs[0])[k] for k in keys], [hist_from(w8_runs[0])[k] for k in keys]), 4),
    }

    evaluations = [
        evaluate_run("w3-r2 (hist=w3-r1)", w3_runs[1], 3, meta, hist_from(w3_runs[0])),
        evaluate_run("w3-r3 (hist=w3-r2)", w3_runs[2], 3, meta, hist_from(w3_runs[1])),
        evaluate_run("w6-r2 (hist=w6-r1)", w6_runs[1], 6, meta, hist_from(w6_runs[0])),
        evaluate_run("w6-r3 (hist=w6-r2)", w6_runs[2], 6, meta, hist_from(w6_runs[1])),
        evaluate_run("w8-r1 (hist=w3-r1)", w8_runs[0], 8, meta, hist_from(w3_runs[0])),
        evaluate_run("w8-r2 (hist=w8-r1)", w8_runs[1], 8, meta, hist_from(w8_runs[0])),
        evaluate_run("w8-r3 (hist=w8-r2)", w8_runs[2], 8, meta, hist_from(w8_runs[1])),
    ]

    scaling = []
    hist_w8_1 = hist_from(w8_runs[0])
    for w in (3, 6, 8, 10, 12, 16, 24, 32, 48):
        scaling.append(evaluate_run("scale-w%d (fixed w8-r2 durs)" % w, w8_runs[1], w, meta, hist_w8_1))

    report = {
        "correlations": correlations,
        "evaluations": evaluations,
        "scaling_fixed_cost_model": scaling,
    }
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n")

    def fmt_s(v):
        return ("%5.2fs" % v) if v is not None else "  n/a "

    def fmt_tw(v):
        return ("%4.2fs" % v) if v is not None else " n/a "

    def fmt_delta(v):
        return ("%+5.2fs" % v) if v is not None else "  n/a "

    def fmt_pct(v):
        return ("%+5.1f%%" % v) if v is not None else "  n/a "

    print("Correlations:", json.dumps(correlations))
    if not any(row["has_decl_order"] for row in evaluations):
        print("Note: declaration metadata missing (--project omitted or incomplete); cur/padded baseline timings and deltas are n/a.")
    print("\nEvaluations (out-of-sample history):")
    for row in evaluations:
        print(
            "  %-22s meas=%5.2fs | cur=%s (tw=%s) | proj-LPT=%5.2fs (%s) | glob-LPT=%5.2fs (%s, %s)"
            % (
                row["label"],
                row["measured_wall_s"],
                fmt_s(row["current_lex_s"]),
                fmt_tw(row["current_lex_waste_s"]),
                row["hist_proj_lpt_s"],
                fmt_delta(row["delta_proj_lpt_s"]),
                row["hist_glob_lpt_s"],
                fmt_delta(row["delta_glob_lpt_s"]),
                fmt_pct(row["delta_glob_lpt_pct"]),
            )
        )
    print("\nFixed-cost scaling (w8-r2 durations, hist=w8-r1):")
    for row in scaling:
        print(
            "  w=%2d | LB=%5.2fs | cur=%s | proj-LPT=%5.2fs (%s) | glob-LPT=%5.2fs (%s, %s) | opt=%5.2fs"
            % (
                row["workers"],
                row["lower_bound_s"],
                fmt_s(row["current_lex_s"]),
                row["hist_proj_lpt_s"],
                fmt_delta(row["delta_proj_lpt_s"]),
                row["hist_glob_lpt_s"],
                fmt_delta(row["delta_glob_lpt_s"]),
                fmt_pct(row["delta_glob_lpt_pct"]),
                row["oracle_glob_lpt_s"],
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
