#!/usr/bin/env python3
"""Audit Emilia's behavioral scenarios, chat polling, and repeated branch journeys."""
import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_RESULTS = PINBALL_ROOT / "perf" / "runs" / "2026-12-29-macos-m4-24gb-emilia"


def parse_scenarios(emilia_root):
    scenarios = []
    for base_name, is_branch in (("branches", True), ("tests", False)):
        base = emilia_root / base_name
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
                    m = re.match(r'(?:test|branch)\s+"([^"]+)"', raw_line)
                    cur = {
                        "kind": kind,
                        "name": m.group(1) if m else line,
                        "file": str(path.relative_to(emilia_root)),
                        "from": None,
                        "steps": [],
                    }
                    section = None
                elif cur is not None and line.startswith('from "'):
                    m = re.match(r'from\s+"([^"]+)"', line)
                    cur["from"] = m.group(1) if m else None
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


def audit_branches(scenarios):
    branches = [s for s in scenarios if s["kind"] == "branch"]
    tests = [s for s in scenarios if s["kind"] == "test"]
    from_counts = Counter(t["from"] or "<root>" for t in tests)

    # Find repeated prefixes of length 1..4 grouped by parent branch
    by_parent = defaultdict(list)
    for t in tests:
        by_parent[t["from"] or "<root>"].append(t)

    prefix_candidates = []
    for parent, group in sorted(by_parent.items()):
        for length in (1, 2, 3, 4):
            prefixes = Counter()
            for t in group:
                if len(t["steps"]) >= length:
                    prefixes[tuple(t["steps"][:length])] += 1
            for pref, count in prefixes.most_common():
                if count >= 2:
                    prefix_candidates.append({
                        "parent": parent,
                        "prefix_len": length,
                        "scenario_count": count,
                        "device_runs_est": count * 2,
                        "steps": list(pref),
                    })
    # Deduplicate keeping maximal interesting prefixes
    prefix_candidates.sort(key=lambda x: (x["scenario_count"] * x["prefix_len"], x["scenario_count"]), reverse=True)
    return {
        "branch_count": len(branches),
        "test_count": len(tests),
        "branches": [
            {"name": b["name"], "from": b["from"], "file": b["file"], "direct_tests": from_counts.get(b["name"], 0)}
            for b in branches
        ],
        "tests_per_parent": dict(from_counts.most_common()),
        "repeated_prefixes_top25": prefix_candidates[:25],
    }


def audit_traces(results_dir):
    out = {}
    for label, name in (("warm_w3", "trace-after-w3-summary.json"), ("warm_w8", "trace-after-w8-summary.json"), ("baseline_w3", "trace-warm-summary.json")):
        path = results_dir / name
        if not path.is_file():
            continue
        d = json.loads(path.read_text())
        ops = d.get("behavioral_ops", {})
        spans = d.get("spans", {})
        slow_steps = d.get("slowest_steps", [])
        chat_poll_steps = [s for s in slow_steps if s.get("id") in ("chat-reply-mentions", "chat-message-visible")]
        out[label] = {
            "wall_clock_s": d.get("wall_clock_s"),
            "test_total_ms": spans.get("test.total", {}).get("total_ms"),
            "browser_text": ops.get("browser.text"),
            "browser_visible": ops.get("browser.visible"),
            "browser_goto": ops.get("browser.goto"),
            "browser_click": ops.get("browser.click"),
            "http_read": ops.get("http.read"),
            "browser_title": ops.get("browser.title"),
            "mock_count": ops.get("mock.count"),
            "chat_poll_in_top15": len(chat_poll_steps),
            "slowest_test": d.get("slowest_tests", [None])[0],
        }
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    out_path = args.out or (args.results_dir / "emilia_audit.json")

    scenarios = parse_scenarios(args.emilia_root)
    # Count scenarios that trigger chat replies (send the chat message)
    ai_reply_scenarios = [
        s["name"] for s in scenarios
        if s["kind"] == "test" and any("I send the chat message" in st for st in s["steps"])
    ]
    # Check Emilia's chatPoller.start delay directly
    page_svelte = (args.emilia_root.parent / "apps/website/src/routes/relationship/+page.svelte").read_text()
    poll_match = re.search(r"chatPoller\.start\([^)]+,\s*(\d+)\)", page_svelte)
    initial_poll_delay_ms = int(poll_match.group(1)) if poll_match else None

    # Count `state I am on ...` checks across all tests (each triggers signed-in-shell GET /api/messages)
    state_page_checks = sum(
        1 for s in scenarios if s["kind"] == "test"
        for st in s["steps"] if st.startswith("state I am on ")
    )

    result = {
        "chat_poller_initial_delay_ms": initial_poll_delay_ms,
        "chat_poller_source": "apps/website/src/routes/relationship/+page.svelte:205",
        "ai_reply_scenarios_count": len(ai_reply_scenarios),
        "ai_reply_scenarios": ai_reply_scenarios,
        "state_page_checks_per_device": state_page_checks,
        "branch_audit": audit_branches(scenarios),
        "trace_audit": audit_traces(args.results_dir),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2))
    print("Saved Emilia audit to %s" % out_path)
    print("chatPoller initial delay: %s ms | AI reply scenarios: %d | state I am on checks: %d" % (
        initial_poll_delay_ms, len(ai_reply_scenarios), state_page_checks
    ))
    print("Top repeated prefixes:")
    for p in result["branch_audit"]["repeated_prefixes_top25"][:10]:
        print("  parent=%r len=%d count=%d (~%d runs): %s" % (p["parent"], p["prefix_len"], p["scenario_count"], p["device_runs_est"], p["steps"]))


if __name__ == "__main__":
    main()
