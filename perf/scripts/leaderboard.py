#!/usr/bin/env python3
"""Generate or verify the cross-machine leaderboard table in perf/README.md."""
import argparse
import json
import sys
from pathlib import Path

PERF_DIR = Path(__file__).resolve().parents[1]
RUNS_DIR = PERF_DIR / "runs"
README_PATH = PERF_DIR / "README.md"
START_MARKER = "<!-- LEADERBOARD:START -->"
END_MARKER = "<!-- LEADERBOARD:END -->"


def fmt_opt(value, suffix=""):
    if value is None:
        return "—"
    if isinstance(value, float):
        return "%.2f%s" % (value, suffix) if suffix == "s" or suffix == "/s" else "%.1f%s" % (value, suffix)
    return "%s%s" % (value, suffix)


def build_table():
    summaries = []
    for path in sorted(RUNS_DIR.glob("*/summary.json")):
        data = json.loads(path.read_text())
        if data.get("schema") != 1:
            raise ValueError("Unsupported summary schema in %s: %r" % (path, data.get("schema")))
        summaries.append((path.parent.name, data))
    summaries.sort(key=lambda item: (item[1].get("date", ""), item[0]), reverse=True)

    lines = [
        "| Run | Machine | Hypervisor / Format | Workload | Config | Cold | Warm Med | Tests/s | VM Ready | Pass Rate |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for run_dir, data in summaries:
        m = data["machine"]
        p = data["pinball"]
        w = data["workload"]
        wl = "%s (%d/%d)" % (w["name"], w["scenarios"], w["executions"])
        hv = "%s (`%s`)" % (m["hypervisor"], p["snapshot_format"])
        for entry in data.get("entries", []):
            lines.append(
                "| [%s](runs/%s/report.md) | [%s](machines/%s.md) | %s | %s | `%s` | %s | **%s** | %s | %s | %s |"
                % (
                    data["date"],
                    run_dir,
                    m["label"],
                    data["machine_id"],
                    hv,
                    wl,
                    entry["label"],
                    fmt_opt(entry.get("cold_s"), "s"),
                    fmt_opt(entry.get("warm_med_s"), "s"),
                    fmt_opt(entry.get("tests_per_sec"), "/s"),
                    fmt_opt(entry.get("vm_ready_med_ms"), "ms"),
                    entry.get("pass_rate", "—"),
                )
            )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="Rewrite leaderboard block in perf/README.md")
    parser.add_argument("--check", action="store_true", help="Fail if perf/README.md leaderboard is stale")
    args = parser.parse_args()

    table = build_table()
    if not args.update and not args.check:
        print(table)
        return

    text = README_PATH.read_text()
    if START_MARKER not in text or END_MARKER not in text:
        raise SystemExit("Missing leaderboard markers in %s" % README_PATH)
    before, rest = text.split(START_MARKER, 1)
    current, after = rest.split(END_MARKER, 1)
    expected = "\n" + table + "\n"
    if args.check:
        if current != expected:
            print("perf/README.md leaderboard is out of date. Run: python3 perf/scripts/leaderboard.py --update", file=sys.stderr)
            sys.exit(1)
        print("perf/README.md leaderboard is up to date.")
        return
    README_PATH.write_text(before + START_MARKER + expected + END_MARKER + after)
    print("Updated leaderboard in %s" % README_PATH)


if __name__ == "__main__":
    main()
