#!/usr/bin/env python3
"""Merge PINBALL_TRACE_DIR jsonl events into Chrome trace JSON, summary stats, and SVG Gantt timeline."""
import argparse
import html
import json
import math
import statistics
from pathlib import Path


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return ordered[f]
    return ordered[f] * (c - k) + ordered[c] * (k - f)


def summarize_ms(values_ms):
    if not values_ms:
        return {"count": 0}
    return {
        "count": len(values_ms),
        "total_ms": round(sum(values_ms), 2),
        "min_ms": round(min(values_ms), 2),
        "mean_ms": round(statistics.mean(values_ms), 2),
        "median_ms": round(statistics.median(values_ms), 2),
        "p95_ms": round(pct(values_ms, 95), 2),
        "p99_ms": round(pct(values_ms, 99), 2),
        "max_ms": round(max(values_ms), 2),
    }


def load_events(trace_dir):
    events = []
    for path in sorted(Path(trace_dir).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if "ts_us" in ev and "dur_us" in ev and "name" in ev:
                events.append(ev)
    events.sort(key=lambda e: (e["ts_us"], -e["dur_us"]))
    return events


def write_chrome_trace(events, t0_us, out_path):
    trace_events = []
    for ev in events:
        tid = ev.get("tid", 0)
        args = ev.get("args") or {}
        trace_events.append({
            "cat": ev.get("cat", "pinball"),
            "name": ev["name"],
            "ph": "X",
            "ts": ev["ts_us"] - t0_us,
            "dur": ev["dur_us"],
            "pid": ev.get("pid", 0),
            "tid": tid,
            "args": args,
        })
    Path(out_path).write_text(json.dumps({"traceEvents": trace_events}))


def build_svg_timeline(events, t0_us, wall_us, out_path):
    # Group test.total and key child phases by workerIndex (or pid if missing)
    lanes = {}
    for ev in events:
        if ev["name"] not in (
            "test.total",
            "snapshot.restore",
            "snapshot.save",
            "step.mutate",
            "step.observe",
            "step.remember",
            "worker.spawn",
            "worker.dispose",
            "cli.playwright_exec",
            "cli.parse_and_resolve",
            "cli.qemu_config_and_fingerprint",
        ):
            continue
        args = ev.get("args") or {}
        if ev["name"].startswith("cli."):
            lane = "CLI"
        elif "workerIndex" in args:
            lane = "worker-%s" % args["workerIndex"]
        else:
            continue
        lanes.setdefault(lane, []).append(ev)

    lane_names = sorted(lanes.keys(), key=lambda x: (0 if x == "CLI" else 1, int(x.split("-")[1]) if x.startswith("worker-") else 0))
    if not lane_names:
        return

    width = 1600
    left_margin = 120
    right_margin = 40
    top_margin = 60
    lane_height = 56
    bottom_margin = 40
    chart_w = width - left_margin - right_margin
    height = top_margin + len(lane_names) * lane_height + bottom_margin
    total_s = max(wall_us / 1e6, 1.0)

    def x_of(ts_us):
        return left_margin + ((ts_us - t0_us) / max(wall_us, 1)) * chart_w

    colors = {
        "cli.parse_and_resolve": "#64748b",
        "cli.qemu_config_and_fingerprint": "#475569",
        "cli.playwright_exec": "#cbd5e1",
        "test.total": "#e2e8f0",
        "worker.spawn": "#94a3b8",
        "snapshot.restore": "#f59e0b",
        "snapshot.save": "#ef4444",
        "step.mutate": "#3b82f6",
        "step.observe": "#10b981",
        "step.remember": "#8b5cf6",
        "worker.dispose": "#6366f1",
    }

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (width, height, width, height),
        '<style>text{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;fill:#0f172a}.title{font-size:15px;font-weight:700}.legend{font-size:10px}</style>',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="%d" y="24" class="title">Pinball Execution Timeline (wall: %.2fs, lanes: %d)</text>' % (left_margin, total_s, len(lane_names)),
    ]

    # Legend
    lx = left_margin
    for label, key in [
        ("restore", "snapshot.restore"),
        ("save", "snapshot.save"),
        ("mutate", "step.mutate"),
        ("observe", "step.observe"),
        ("remember", "step.remember"),
        ("spawn", "worker.spawn"),
        ("dispose", "worker.dispose"),
        ("test span", "test.total"),
    ]:
        parts.append('<rect x="%d" y="34" width="10" height="10" fill="%s"/>' % (lx, colors[key]))
        parts.append('<text x="%d" y="43" class="legend">%s</text>' % (lx + 14, label))
        lx += 78

    # Time grid
    step_s = 10 if total_s > 60 else (5 if total_s > 25 else 2)
    t = 0
    while t <= math.ceil(total_s):
        gx = left_margin + (t / total_s) * chart_w
        parts.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="#f1f5f9" stroke-width="1"/>' % (gx, top_margin, gx, height - bottom_margin))
        parts.append('<text x="%.1f" y="%d" text-anchor="middle">%ds</text>' % (gx, height - 18, t))
        t += step_s

    layer_order = {
        "cli.playwright_exec": 0,
        "test.total": 1,
        "cli.parse_and_resolve": 2,
        "cli.qemu_config_and_fingerprint": 2,
        "worker.spawn": 3,
        "snapshot.restore": 3,
        "snapshot.save": 3,
        "worker.dispose": 3,
        "step.mutate": 4,
        "step.observe": 4,
        "step.remember": 4,
    }

    for idx, lane in enumerate(lane_names):
        y = top_margin + idx * lane_height
        parts.append('<rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>' % (left_margin, y, chart_w, lane_height - 6, "#f8fafc" if idx % 2 == 0 else "#f1f5f9"))
        parts.append('<text x="%d" y="%d" text-anchor="end">%s</text>' % (left_margin - 10, y + 28, html.escape(lane)))
        lane_events = sorted(lanes[lane], key=lambda e: layer_order.get(e["name"], 5))
        for ev in lane_events:
            x = x_of(ev["ts_us"])
            w = max(1.0, (ev["dur_us"] / max(wall_us, 1)) * chart_w)
            layer = layer_order.get(ev["name"], 5)
            if layer <= 1:
                ry, rh = y + 6, lane_height - 18
            else:
                ry, rh = y + 12, lane_height - 30
            tip = "%s: %.1fms %s" % (ev["name"], ev["dur_us"] / 1000.0, json.dumps(ev.get("args") or {}))
            parts.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s" rx="2"><title>%s</title></rect>' % (x, ry, w, rh, colors.get(ev["name"], "#64748b"), html.escape(tip)))

    parts.append("</svg>")
    Path(out_path).write_text("\n".join(parts))


def analyze(trace_dir, out_summary=None, out_chrome=None, out_svg=None):
    events = load_events(trace_dir)
    if not events:
        raise SystemExit("No trace events found in %s" % trace_dir)
    t0_us = min(e["ts_us"] for e in events)
    t1_us = max(e["ts_us"] + e["dur_us"] for e in events)
    wall_us = max(1, t1_us - t0_us)

    by_name = {}
    by_cat = {}
    for ev in events:
        ms = ev["dur_us"] / 1000.0
        by_name.setdefault(ev["name"], []).append(ms)
        by_cat.setdefault(ev.get("cat", "pinball"), []).append(ms)

    # Calculate key phase timings
    cli_pw = [e for e in events if e["name"] == "cli.playwright_exec"]
    test_events = [e for e in events if e["name"] == "test.total"]
    pw_startup_ms = None
    pw_teardown_ms = None
    if cli_pw and test_events:
        pw_start = cli_pw[0]["ts_us"]
        pw_end = cli_pw[0]["ts_us"] + cli_pw[0]["dur_us"]
        first_test = min(e["ts_us"] for e in test_events)
        last_test = max(e["ts_us"] + e["dur_us"] for e in test_events)
        pw_startup_ms = round((first_test - pw_start) / 1000.0, 2)
        pw_teardown_ms = round((pw_end - last_test) / 1000.0, 2)

    # Active concurrency across 100ms buckets using test.total
    bucket_us = 100_000
    n_buckets = max(1, math.ceil(wall_us / bucket_us))
    active_counts = [0] * n_buckets
    for ev in test_events:
        b0 = max(0, int((ev["ts_us"] - t0_us) // bucket_us))
        b1 = min(n_buckets - 1, int((ev["ts_us"] + ev["dur_us"] - t0_us) // bucket_us))
        for b in range(b0, b1 + 1):
            active_counts[b] += 1
    max_conc = max(active_counts) if active_counts else 0
    avg_conc = round(sum(active_counts) / len(active_counts), 2) if active_counts else 0

    # Per-worker totals & idle time
    worker_intervals = {}
    for ev in test_events:
        w = (ev.get("args") or {}).get("workerIndex", "unknown")
        worker_intervals.setdefault(str(w), []).append((ev["ts_us"], ev["ts_us"] + ev["dur_us"], ev))
    worker_stats = {}
    if test_events:
        first_t = min(e["ts_us"] for e in test_events)
        last_t = max(e["ts_us"] + e["dur_us"] for e in test_events)
        active_window_ms = (last_t - first_t) / 1000.0
        for w, items in sorted(worker_intervals.items()):
            busy_ms = sum((b - a) for a, b, _ in items) / 1000.0
            worker_stats[w] = {
                "tests": len(items),
                "busy_ms": round(busy_ms, 2),
                "idle_ms": round(max(0.0, active_window_ms - busy_ms), 2),
                "utilization_pct": round(100.0 * busy_ms / active_window_ms, 1) if active_window_ms > 0 else 0,
            }

    # Slowest tests & steps
    slowest_tests = sorted(
        [
            {
                "test": (e.get("args") or {}).get("test"),
                "project": (e.get("args") or {}).get("project"),
                "worker": (e.get("args") or {}).get("workerIndex"),
                "dur_ms": round(e["dur_us"] / 1000.0, 2),
                "start_s": round((e["ts_us"] - t0_us) / 1e6, 2),
            }
            for e in test_events
        ],
        key=lambda x: x["dur_ms"],
        reverse=True,
    )[:15]

    step_events = [e for e in events if e["name"] in ("step.mutate", "step.observe", "step.remember")]
    by_op = {}
    for e in step_events:
        args = e.get("args") or {}
        op = args.get("op") or args.get("id") or e["name"]
        by_op.setdefault(op, []).append(e["dur_us"] / 1000.0)
    slowest_steps = sorted(
        [
            {
                "name": e["name"],
                "op": (e.get("args") or {}).get("op"),
                "id": (e.get("args") or {}).get("id"),
                "test": (e.get("args") or {}).get("test"),
                "project": (e.get("args") or {}).get("project"),
                "dur_ms": round(e["dur_us"] / 1000.0, 2),
                "detail": {k: v for k, v in (e.get("args") or {}).items() if k not in ("test", "project", "workerIndex")},
            }
            for e in step_events
        ],
        key=lambda x: x["dur_ms"],
        reverse=True,
    )[:15]

    # Exclusive-ish breakdown of cumulative leaf operations inside test.total
    span_summary = {name: summarize_ms(vals) for name, vals in sorted(by_name.items(), key=lambda kv: sum(kv[1]), reverse=True)}
    op_summary = {op: summarize_ms(vals) for op, vals in sorted(by_op.items(), key=lambda kv: sum(kv[1]), reverse=True)}

    summary = {
        "trace_dir": str(trace_dir),
        "event_count": len(events),
        "wall_clock_ms": round(wall_us / 1000.0, 2),
        "wall_clock_s": round(wall_us / 1e6, 3),
        "playwright_startup_ms": pw_startup_ms,
        "playwright_teardown_ms": pw_teardown_ms,
        "test_count": len(test_events),
        "max_active_concurrency": max_conc,
        "avg_active_concurrency": avg_conc,
        "worker_stats": worker_stats,
        "spans": span_summary,
        "behavioral_ops": op_summary,
        "slowest_tests": slowest_tests,
        "slowest_steps": slowest_steps,
    }

    if out_summary:
        Path(out_summary).parent.mkdir(parents=True, exist_ok=True)
        Path(out_summary).write_text(json.dumps(summary, indent=2))
    if out_chrome:
        Path(out_chrome).parent.mkdir(parents=True, exist_ok=True)
        write_chrome_trace(events, t0_us, out_chrome)
    if out_svg:
        Path(out_svg).parent.mkdir(parents=True, exist_ok=True)
        build_svg_timeline(events, t0_us, wall_us, out_svg)

    print("Wall clock: %.2fs (%d events, %d tests)" % (summary["wall_clock_s"], len(events), len(test_events)))
    print("Playwright startup: %s ms | teardown: %s ms | avg/max conc: %s / %d" % (pw_startup_ms, pw_teardown_ms, avg_conc, max_conc))
    print("\nTop spans by cumulative ms:")
    print("%-34s %6s %10s %9s %9s %9s %9s" % ("span", "count", "total_ms", "med_ms", "p95_ms", "p99_ms", "max_ms"))
    for name, st in list(span_summary.items())[:25]:
        print("%-34s %6d %10.1f %9.1f %9.1f %9.1f %9.1f" % (name, st["count"], st["total_ms"], st["median_ms"], st["p95_ms"], st["p99_ms"], st["max_ms"]))
    print("\nTop behavioral ops by cumulative ms:")
    for op, st in list(op_summary.items())[:15]:
        print("%-34s %6d %10.1f %9.1f %9.1f %9.1f %9.1f" % (op, st["count"], st["total_ms"], st["median_ms"], st["p95_ms"], st["p99_ms"], st["max_ms"]))
    print("\nWorker stats:")
    for w, ws in worker_stats.items():
        print("  worker-%s: tests=%d busy=%.1fs idle=%.1fs util=%.1f%%" % (w, ws["tests"], ws["busy_ms"] / 1000, ws["idle_ms"] / 1000, ws["utilization_pct"]))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("trace_dir")
    p.add_argument("--summary")
    p.add_argument("--chrome-trace")
    p.add_argument("--svg")
    args = p.parse_args()
    analyze(args.trace_dir, args.summary, args.chrome_trace, args.svg)


if __name__ == "__main__":
    main()
