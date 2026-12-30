#!/usr/bin/env python3
"""Interleaved multi-variant runner for a Pinball benchmark project.

Usage: run_interleaved.py --project /path/to/app --label B --out-dir D --artifact-dir D2 \
   --variant A=/path/to/repoA --variant B=/path/to/repoB --rounds 5 --workers 8 [--cold-variants B] [--cpus N]

Set --project or PINBALL_BENCH_PROJECT to the host app root (containing pinball/pinball.toml)
or directly to its pinball/ directory (containing pinball.toml).

Variants share one snapshot cache (max_cache_gib raised for the run) so each variant's snapshots
stay warm while the others run. Any run with snapshots_created > 0 is classified as cold,
excluded from warm statistics, and replenished up to the requested warm round count.
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from urllib.parse import parse_qsl

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import baseline  # noqa: E402

FILES = ("index.js", "index.ts", "qemu.py", "mock_server.py", "guest-adapter.py", "managed_guest.py")


def resolve_project_dir(raw):
    if not raw:
        raise SystemExit("Missing benchmark project path: pass --project or set PINBALL_BENCH_PROJECT.")
    p = Path(raw).expanduser().resolve()
    if (p / "pinball.toml").is_file():
        return p
    if (p / "pinball" / "pinball.toml").is_file():
        return p / "pinball"
    raise SystemExit("No pinball.toml found under %s (or %s/pinball)" % (p, p))


def sh(h, name):
    return hashlib.sha256((h / name).read_bytes()).hexdigest()


def hashes(d):
    return {n: sh(d, n) for n in FILES}


def parse_variant_spec(raw):
    name, spec = raw.split("=", 1)
    if "?" in spec:
        repo, query = spec.split("?", 1)
        overrides = dict(parse_qsl(query, keep_blank_values=True))
    else:
        repo, overrides = spec, {}
    return name, repo, overrides


def set_toml_value(path, key, val):
    t = path.read_text()
    rendered = val if isinstance(val, int) else json.dumps(str(val))
    pattern = re.compile(r"^([ \t]*%s[ \t]*=[ \t]*).*$" % re.escape(key), flags=re.M)
    t2, c = pattern.subn(lambda m: m.group(1) + str(rendered), t, count=1)
    if c == 0:
        # Insert inside the same guest/readiness table as ready_path when possible.
        ready_re = re.compile(r"(^[ \t]*ready_path[ \t]*=[^\n]*$)", flags=re.M)
        if key == "restore_path" and ready_re.search(t):
            t2 = ready_re.sub(lambda m: m.group(1) + "\nrestore_path = " + str(rendered), t, count=1)
            c = 1
        elif key == "cpus":
            t2, c = re.subn(r"(^memory_mib\s*=\s*\d+)", r"\1\ncpus = %s" % rendered, t, flags=re.M)
        if c == 0:
            raise RuntimeError("cannot set " + key)
    path.write_text(t2)


def set_toml(path, key, val):
    set_toml_value(path, key, val)


def apply_base_toml(path, base_text, max_cache_gib, cpus, workers, overrides):
    path.write_text(base_text)
    set_toml_value(path, "max_cache_gib", max_cache_gib)
    if cpus:
        set_toml_value(path, "cpus", cpus)
    set_toml_value(path, "max_concurrent", workers)
    for k, v in overrides.items():
        if v.isdigit():
            set_toml_value(path, k, int(v))
        else:
            set_toml_value(path, k, v)


def noise():
    ps = subprocess.run(["ps", "-axo", "pid,pcpu,rss,comm"], text=True, capture_output=True).stdout
    rows = []
    for l in ps.splitlines()[1:]:
        p = l.split(None, 3)
        if len(p) == 4:
            try:
                rows.append((float(p[1]), int(p[0]), int(p[2]), p[3][:120]))
            except ValueError:
                pass
    rows.sort(reverse=True)
    return {"t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "mem": baseline.parse_memory_pressure(), "swap": baseline.parse_swapusage(),
            "top": [{"pid": a[1], "cpu": a[0], "rss_kib": a[2], "comm": a[3]} for a in rows[:6]]}


def prep(repo, dest, skip_build):
    repo = Path(repo)
    if not skip_build:
        baseline.run_cmd(["cargo", "build", "--release", "--locked"], cwd=repo)
    baseline.run_cmd(["node", "runtime/scripts/build.mjs"], cwd=repo)
    cli = repo / "target" / "release" / "pinball"
    for n in FILES:
        shutil.copy2(repo / "runtime" / n, dest / n)
    if (dest / "managed").exists():
        shutil.rmtree(dest / "managed")
    shutil.copytree(repo / "runtime" / "managed", dest / "managed")
    h = hashes(dest)
    assert h == hashes(repo / "runtime"), "runtime sync mismatch"
    sha = baseline.run_cmd(["git", "-C", str(repo), "rev-parse", "HEAD"]).stdout.strip()
    return cli, h, sha


def is_cold_run(run_obj):
    return int(run_obj.get("snapshots_created") or 0) > 0


def run_benchmark(a, project_dir):
    dest = project_dir / "node_modules" / "pinball-runtime"
    a.out_dir.mkdir(parents=True, exist_ok=True)
    a.artifact_dir.mkdir(parents=True, exist_ok=True)
    parsed_variants = [parse_variant_spec(v) for v in a.variant]
    variants = [(name, repo) for name, repo, _ in parsed_variants]
    variant_map = {name: (repo, overrides) for name, repo, overrides in parsed_variants}
    toml = project_dir / "pinball.toml"
    orig = toml.read_text()
    cold = [x for x in a.cold_variants.split(",") if x]
    env_extra = dict(e.split("=", 1) for e in a.env)
    runs = []
    info = {}
    meta0 = None
    warm_counts = {name: 0 for name, _ in variants}
    try:
        set_toml(toml, "max_cache_gib", a.max_cache_gib)
        if a.cpus:
            set_toml(toml, "cpus", a.cpus)
        n0 = noise()
        for name, repo, overrides in parsed_variants:
            cli, h, sha = prep(repo, dest, a.skip_build)
            info[name] = {"repo": repo, "sha": sha, "runtime_sha256": h, "toml_overrides": overrides,
                          "branch": baseline.run_cmd(["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()}
            if meta0 is None:
                meta0 = baseline.collect_metadata(cli, project_dir)
        os.environ.update(env_extra)
        for name in cold:
            repo, overrides = variant_map[name]
            cli, h, sha = prep(repo, dest, True)
            apply_base_toml(toml, orig, a.max_cache_gib, a.cpus, a.cold_workers, overrides)
            r = baseline.run_suite(cli, project_dir, "%s-w%d-cold" % (name, a.cold_workers))
            r["variant"] = name
            r["is_cold"] = True
            runs.append(r)
        max_rounds = a.rounds + 2
        rnd = 0
        while rnd < max_rounds and any(warm_counts[n] < a.rounds for n, _ in variants):
            rnd += 1
            order = parsed_variants if rnd % 2 == 1 else list(reversed(parsed_variants))
            for name, repo, overrides in order:
                if rnd > a.rounds and warm_counts[name] >= a.rounds:
                    continue
                cli, h, sha = prep(repo, dest, True)
                apply_base_toml(toml, orig, a.max_cache_gib, a.cpus, a.workers, overrides)
                r = baseline.run_suite(cli, project_dir, "%s-w%d-warm-r%d" % (name, a.workers, rnd))
                r["variant"] = name
                r["round"] = rnd
                if is_cold_run(r):
                    r["label"] = "%s-w%d-cold-auto-r%d" % (name, a.workers, rnd)
                    r["is_cold"] = True
                elif r.get("exit_code") == 0:
                    warm_counts[name] += 1
                runs.append(r)
        if a.trace:
            for name, repo, overrides in parsed_variants:
                cli, h, sha = prep(repo, dest, True)
                apply_base_toml(toml, orig, a.max_cache_gib, a.cpus, a.workers, overrides)
                td = Path("/tmp/pb-trace-%s-%s-w%d" % (a.label.lower(), name.lower(), a.workers))
                shutil.rmtree(td, ignore_errors=True)
                r = baseline.run_suite(cli, project_dir, "%s-w%d-trace" % (name, a.workers), trace_dir=td)
                r["variant"] = name
                if is_cold_run(r):
                    r["is_cold"] = True
                runs.append(r)
                ts = a.out_dir / ("trace-%s-%s-w%d-summary.json" % (a.label.lower(), name.lower(), a.workers))
                baseline.run_cmd([sys.executable, str(SCRIPTS_DIR / "analyze_trace.py"), str(td), "--summary", str(ts),
                                  "--chrome-trace", str(a.artifact_dir / ("trace-%s-%s.json" % (a.label.lower(), name.lower()))),
                                  "--svg", str(a.artifact_dir / ("timeline-%s-%s.svg" % (a.label.lower(), name.lower())))])
        n1 = noise()
    finally:
        toml.write_text(orig)
    stats = {}
    for name, _ in variants:
        w = [
            r["wall_s"]
            for r in runs
            if r.get("variant") == name
            and "-warm-" in r["label"]
            and r["exit_code"] == 0
            and not is_cold_run(r)
        ]
        stats[name] = baseline.summarize(w)
        c = [
            r["wall_s"]
            for r in runs
            if r.get("variant") == name
            and (r["label"].endswith("-cold") or r.get("is_cold") or is_cold_run(r))
        ]
        stats[name]["cold_wall_s"] = c[0] if c else None
        if len(c) > 1:
            stats[name]["cold_runs_wall_s"] = c
    out = {"label": a.label, "workers": a.workers, "cpus": a.cpus, "variants": info, "stats": stats,
           "all_passed": all(r["exit_code"] == 0 and r["by_status"].get("passed") == r["total_runs"] for r in runs),
           "host_noise_before": n0, "host_noise_after": n1, "env": env_extra,
           "metadata_common": {k: meta0[k] for k in ("host", "versions", "guest")}, "runs": runs}
    p = a.out_dir / ("matrix-%s.json" % a.label.lower())
    p.write_text(json.dumps(out, indent=1))
    return p, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=os.environ.get("PINBALL_BENCH_PROJECT"),
                    help="Target Pinball project root or pinball/ directory (or set PINBALL_BENCH_PROJECT)")
    ap.add_argument("--label", required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--artifact-dir", type=Path, required=True)
    ap.add_argument("--variant", action="append", required=True, help="NAME=/repo/path[?key=val&...]")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--cpus", type=int, default=None)
    ap.add_argument("--cold-variants", default="", help="comma list of variant names to run one cold w=3-style build first (cache of that variant must be absent)")
    ap.add_argument("--cold-workers", type=int, default=3)
    ap.add_argument("--max-cache-gib", type=int, default=160)
    ap.add_argument("--skip-build", action="store_true")
    ap.add_argument("--trace", action="store_true", default=True)
    ap.add_argument("--no-trace", dest="trace", action="store_false")
    ap.add_argument("--env", action="append", default=[])
    a = ap.parse_args()
    project_dir = resolve_project_dir(a.project)
    p, out = run_benchmark(a, project_dir)
    print("SAVED", p)
    print(json.dumps({"stats": out["stats"], "all_passed": out["all_passed"]}, indent=1))


if __name__ == "__main__":
    main()
