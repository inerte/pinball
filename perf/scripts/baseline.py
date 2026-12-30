#!/usr/bin/env python3
"""Reproducible cold/warm baseline benchmark for Pinball running Emilia."""
import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_CLI = PINBALL_ROOT / "target" / "release" / "pinball"
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "baseline.json"


def run_cmd(cmd, cwd=None, check=True, env=None):
    res = subprocess.run(
        cmd, cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    if check and res.returncode != 0:
        raise RuntimeError(
            "Command failed (%s): %s\nstdout: %s\nstderr: %s"
            % (res.returncode, " ".join(str(c) for c in cmd), res.stdout[-2000:], res.stderr[-2000:])
        )
    return res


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


def summarize(values):
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "total": round(sum(values), 2),
        "min": round(min(values), 2),
        "mean": round(statistics.mean(values), 2),
        "median": round(statistics.median(values), 2),
        "p95": round(pct(values, 95), 2),
        "max": round(max(values), 2),
    }


def _read_proc_meminfo():
    info = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                info[key.strip()] = int(parts[0])  # KiB
    except OSError:
        pass
    return info


def parse_vm_stat():
    system = platform.system()
    if system == "Darwin" and shutil.which("vm_stat"):
        res = run_cmd(["vm_stat"], check=False)
        if res.returncode == 0:
            page_size = 16384
            m = re.search(r"page size of (\d+) bytes", res.stdout)
            if m:
                page_size = int(m.group(1))
            stats = {"page_size": page_size}
            for line in res.stdout.splitlines()[1:]:
                if ":" not in line:
                    continue
                key, val = line.split(":", 1)
                val = val.strip().rstrip(".")
                if val.isdigit():
                    stats[key.strip()] = int(val)
            return stats
    if system == "Linux":
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError):
            page_size = 4096
        stats = {"page_size": page_size}
        mapping = {
            "pgpgin": "Pageins",
            "pgpgout": "Pageouts",
            "pswpin": "Swapins",
            "pswpout": "Swapouts",
            "pgfault": "Faults",
        }
        try:
            for line in Path("/proc/vmstat").read_text().splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] in mapping and parts[1].isdigit():
                    stats[mapping[parts[0]]] = int(parts[1])
        except OSError:
            pass
        return stats
    return {"page_size": 4096}


def parse_swapusage():
    system = platform.system()
    if system == "Darwin" and shutil.which("sysctl"):
        res = run_cmd(["sysctl", "-n", "vm.swapusage"], check=False)
        if res.returncode == 0:
            out = res.stdout.strip()
            result = {"raw": out}
            for label in ("total", "used", "free"):
                m = re.search(label + r"\s*=\s*([0-9.]+)M", out)
                if m:
                    result[label + "_mib"] = float(m.group(1))
            return result
    if system == "Linux":
        mem = _read_proc_meminfo()
        if "SwapTotal" in mem and "SwapFree" in mem:
            total = mem["SwapTotal"] / 1024.0
            free = mem["SwapFree"] / 1024.0
            return {
                "raw": "SwapTotal=%dKiB SwapFree=%dKiB" % (mem["SwapTotal"], mem["SwapFree"]),
                "total_mib": round(total, 2),
                "free_mib": round(free, 2),
                "used_mib": round(max(0.0, total - free), 2),
            }
    return {}


def parse_memory_pressure():
    system = platform.system()
    if system == "Darwin" and shutil.which("memory_pressure"):
        out = run_cmd(["memory_pressure", "-Q"], check=False).stdout.strip()
        m = re.search(r"(\d+)%", out)
        return {"raw": out, "free_pct": int(m.group(1)) if m else None}
    if system == "Linux":
        mem = _read_proc_meminfo()
        if mem.get("MemTotal") and "MemAvailable" in mem:
            pct_free = int(round(100.0 * mem["MemAvailable"] / mem["MemTotal"]))
            return {"raw": "MemAvailable=%d/%d KiB" % (mem["MemAvailable"], mem["MemTotal"]), "free_pct": pct_free}
    return {"raw": None, "free_pct": None}


def parse_iostat_d():
    out = run_cmd(["iostat", "-d", "-c", "1"], check=False).stdout
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    if len(lines) < 3:
        return None
    parts = lines[-1].split()
    if len(parts) >= 3:
        try:
            return {"kb_per_t": float(parts[0]), "tps": float(parts[1]), "mb_per_s": float(parts[2])}
        except ValueError:
            return None
    return None


class HostSampler:
    def __init__(self, interval=0.5):
        self.interval = interval
        self.stop_event = threading.Event()
        self.samples = []
        self.thread = None
        self.start_vm = None
        self.start_swap = None
        self.iostat_proc = None
        self.iostat_lines = []

    def _sample_procs(self):
        out = run_cmd(["ps", "-axo", "pid,pcpu,rss,comm"], check=False).stdout
        groups = {
            "qemu": {"count": 0, "cpu_pct": 0.0, "rss_kib": 0},
            "node": {"count": 0, "cpu_pct": 0.0, "rss_kib": 0},
            "python": {"count": 0, "cpu_pct": 0.0, "rss_kib": 0},
        }
        for line in out.splitlines()[1:]:
            parts = line.split(None, 3)
            if len(parts) < 4:
                continue
            try:
                cpu = float(parts[1])
                rss = int(parts[2])
            except ValueError:
                continue
            comm = parts[3].lower()
            if "qemu-system" in comm:
                g = groups["qemu"]
            elif "node" in comm:
                g = groups["node"]
            elif "python" in comm:
                g = groups["python"]
            else:
                continue
            g["count"] += 1
            g["cpu_pct"] += cpu
            g["rss_kib"] += rss
        return groups

    def _loop(self):
        while not self.stop_event.is_set():
            t = time.monotonic() - self.t0
            self.samples.append({
                "t_s": round(t, 2),
                "procs": self._sample_procs(),
                "mem_free_pct": parse_memory_pressure()["free_pct"],
            })
            self.stop_event.wait(self.interval)

    def _read_iostat(self):
        if not self.iostat_proc or not self.iostat_proc.stdout:
            return
        for line in self.iostat_proc.stdout:
            s = line.strip()
            if not s or s.startswith("disk") or s.startswith("KB/t"):
                continue
            parts = s.split()
            if len(parts) >= 3:
                try:
                    self.iostat_lines.append({"kb_per_t": float(parts[0]), "tps": float(parts[1]), "mb_per_s": float(parts[2])})
                except ValueError:
                    pass

    def start(self):
        self.t0 = time.monotonic()
        self.start_vm = parse_vm_stat()
        self.start_swap = parse_swapusage()
        self.iostat_lines = []
        self.iostat_proc = None
        self.iostat_thread = None
        if shutil.which("iostat"):
            iostat_cmd = ["iostat", "-d", "-w", "1"] if platform.system() == "Darwin" else ["iostat", "-d", "-k", "1"]
            try:
                self.iostat_proc = subprocess.Popen(
                    iostat_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                self.iostat_thread = threading.Thread(target=self._read_iostat, daemon=True)
                self.iostat_thread.start()
            except OSError:
                self.iostat_proc = None
                self.iostat_thread = None
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        if self.iostat_proc:
            try:
                self.iostat_proc.terminate()
                self.iostat_proc.wait(timeout=3)
            except Exception:
                self.iostat_proc.kill()
            if self.iostat_thread:
                self.iostat_thread.join(timeout=2)
        end_vm = parse_vm_stat()
        end_swap = parse_swapusage()
        page_size = end_vm.get("page_size", 16384)
        vm_delta = {}
        for k in ("Pageins", "Pageouts", "Swapins", "Swapouts", "Compressions", "Decompressions", "Faults"):
            if k in self.start_vm and k in end_vm:
                vm_delta[k] = end_vm[k] - self.start_vm[k]
        qemu_cpus = [s["procs"]["qemu"]["cpu_pct"] for s in self.samples]
        qemu_rss_mib = [s["procs"]["qemu"]["rss_kib"] / 1024.0 for s in self.samples]
        qemu_counts = [s["procs"]["qemu"]["count"] for s in self.samples]
        total_cpus = [
            s["procs"]["qemu"]["cpu_pct"] + s["procs"]["node"]["cpu_pct"] + s["procs"]["python"]["cpu_pct"]
            for s in self.samples
        ]
        free_pcts = [s["mem_free_pct"] for s in self.samples if s["mem_free_pct"] is not None]
        # Skip the first iostat line (cumulative since boot)
        io_samples = self.iostat_lines[1:] if len(self.iostat_lines) > 1 else []
        io_mb_s = [x["mb_per_s"] for x in io_samples]
        io_tps = [x["tps"] for x in io_samples]
        return {
            "sample_count": len(self.samples),
            "qemu_count_max": max(qemu_counts) if qemu_counts else 0,
            "qemu_cpu_pct": summarize(qemu_cpus),
            "qemu_rss_mib": summarize(qemu_rss_mib),
            "total_tracked_cpu_pct": summarize(total_cpus),
            "mem_free_pct": summarize(free_pcts),
            "disk_io_mb_s": summarize(io_mb_s),
            "disk_io_tps": summarize(io_tps),
            "swap_start_mib": self.start_swap.get("used_mib"),
            "swap_end_mib": end_swap.get("used_mib"),
            "swap_delta_mib": round(
                (end_swap.get("used_mib") or 0) - (self.start_swap.get("used_mib") or 0), 2
            ),
            "vm_page_size": page_size,
            "vm_delta": vm_delta,
            "pageout_mib": round(vm_delta.get("Pageouts", 0) * page_size / 1048576.0, 2),
            "swapout_mib": round(vm_delta.get("Swapouts", 0) * page_size / 1048576.0, 2),
        }


def collect_metadata(cli, emilia_root):
    def safe_out(cmd, cwd=None):
        try:
            res = run_cmd(cmd, cwd=cwd, check=False)
            return res.stdout.strip() if res.returncode == 0 else None
        except OSError:
            return None

    guest_dir = emilia_root / ".pinball" / "managed-environment"
    guest_json = json.loads((guest_dir / "guest.json").read_text()) if (guest_dir / "guest.json").is_file() else None
    guest_sizes = {}
    if guest_dir.is_dir():
        for name in ("vmlinuz", "initrd", "root.qcow2", "guest.json"):
            p = guest_dir / name
            if p.is_file():
                guest_sizes[name] = p.stat().st_size

    branches = json.loads(run_cmd([str(cli), "branch", "list", "--root", str(emilia_root), "--json"]).stdout)
    cache_stats = json.loads(run_cmd([str(cli), "cache", "stats", "--root", str(emilia_root)]).stdout)
    cache_list = json.loads(run_cmd([str(cli), "cache", "list", "--root", str(emilia_root), "--json"]).stdout)

    emilia_pkg = json.loads((emilia_root / "package.json").read_text())
    pw_pkg = json.loads((emilia_root / "node_modules" / "@playwright" / "test" / "package.json").read_text())

    system = platform.system()
    arch = platform.machine()
    qemu_bin = "qemu-system-aarch64" if arch in ("arm64", "aarch64") else "qemu-system-x86_64"
    if system == "Darwin":
        host_info = {
            "cpu": safe_out(["sysctl", "-n", "machdep.cpu.brand_string"]),
            "logical_cpus": int(safe_out(["sysctl", "-n", "hw.ncpu"]) or 0),
            "perf_cpus": int(safe_out(["sysctl", "-n", "hw.perflevel0.physicalcpu"]) or 0),
            "eff_cpus": int(safe_out(["sysctl", "-n", "hw.perflevel1.physicalcpu"]) or 0),
            "memory_bytes": int(safe_out(["sysctl", "-n", "hw.memsize"]) or 0),
            "hvf_supported": safe_out(["sysctl", "-n", "kern.hv_support"]) == "1",
            "os": safe_out(["sw_vers", "-productVersion"]),
            "os_build": safe_out(["sw_vers", "-buildVersion"]),
            "arch": arch,
            "disk_df": safe_out(["df", "-k", str(emilia_root)]),
        }
    else:
        cpu_model = None
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
        mem = _read_proc_meminfo()
        host_info = {
            "cpu": cpu_model,
            "logical_cpus": os.cpu_count() or 0,
            "perf_cpus": None,
            "eff_cpus": None,
            "memory_bytes": mem.get("MemTotal", 0) * 1024,
            "kvm_available": Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK),
            "os": platform.platform(),
            "os_build": platform.release(),
            "arch": arch,
            "disk_df": safe_out(["df", "-k", str(emilia_root)]),
        }

    return {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": host_info,
        "versions": {
            "qemu": (safe_out([qemu_bin, "--version"]) or "").splitlines()[0:1],
            "qemu_img": (safe_out(["qemu-img", "--version"]) or "").splitlines()[0:1],
            "node": safe_out(["node", "--version"]),
            "pnpm": safe_out(["corepack", "pnpm", "--version"]),
            "playwright": pw_pkg.get("version"),
            "rustc": safe_out(["rustc", "--version"]),
            "python3": safe_out(["python3", "--version"]),
            "pinball_sha": safe_out(["git", "-C", str(PINBALL_ROOT), "rev-parse", "HEAD"]),
            "pinball_branch": safe_out(["git", "-C", str(PINBALL_ROOT), "rev-parse", "--abbrev-ref", "HEAD"]),
            "emilia_sha": safe_out(["git", "-C", str(emilia_root.parent), "rev-parse", "HEAD"]),
            "emilia_branch": safe_out(["git", "-C", str(emilia_root.parent), "rev-parse", "--abbrev-ref", "HEAD"]),
            "emilia_pinball_runtime": emilia_pkg.get("devDependencies", {}).get("pinball-runtime"),
        },
        "pinball_toml": (emilia_root / "pinball.toml").read_text(),
        "guest": {
            "manifest": guest_json,
            "file_sizes_bytes": guest_sizes,
        },
        "branches": [
            {"name": b["name"], "parent": b["parent"], "tests_count": len(b.get("tests", []))}
            for b in branches
        ],
        "cache_stats_initial": cache_stats,
        "cache_entries_initial": [
            {
                "name": e.get("name"),
                "project": e.get("fingerprints", {}).get("project"),
                "format": e.get("format"),
                "allocated_bytes": e.get("allocated_bytes"),
                "vm_state_bytes": e.get("vm_state_bytes"),
            }
            for e in cache_list
        ],
    }


def run_suite(cli, emilia_root, label, trace_dir=None):
    env = os.environ.copy()
    if trace_dir is not None:
        Path(trace_dir).mkdir(parents=True, exist_ok=True)
        env["PINBALL_TRACE_DIR"] = str(trace_dir)
    sampler = HostSampler(interval=0.5)
    sampler.start()
    t0 = time.monotonic()
    res = subprocess.run(
        [str(cli), "run", "--root", str(emilia_root), "--json"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    wall_s = time.monotonic() - t0
    host_metrics = sampler.stop()

    tests = []
    errors = []
    summary_status = None
    snapshots_created = 0
    snapshots_restored = 0
    create_step_ms = []

    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "test":
            tests.append({
                "title": ev.get("title"),
                "environment": ev.get("environment"),
                "status": ev.get("status"),
                "duration_ms": ev.get("duration_ms"),
            })
            for step in ev.get("steps", []):
                title = step.get("title", "")
                if title.startswith("Restore cached branch "):
                    snapshots_restored += 1
                elif title.startswith("Create snapshot "):
                    snapshots_created += 1
                    create_step_ms.append(step.get("duration_ms", 0))
        elif ev.get("type") == "error":
            errors.append(ev.get("message"))
        elif ev.get("type") == "summary":
            summary_status = ev.get("status")

    by_status = {}
    by_env = {}
    for t in tests:
        by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        by_env[t["environment"]] = by_env.get(t["environment"], 0) + 1

    durations = [t["duration_ms"] for t in tests if t.get("duration_ms") is not None]
    slowest = sorted(tests, key=lambda t: t.get("duration_ms") or 0, reverse=True)[:10]

    result = {
        "label": label,
        "exit_code": res.returncode,
        "summary_status": summary_status,
        "wall_s": round(wall_s, 3),
        "total_runs": len(tests),
        "tests_per_sec": round(len(tests) / wall_s, 3) if wall_s > 0 else 0,
        "by_status": by_status,
        "by_environment": by_env,
        "snapshots_created": snapshots_created,
        "snapshots_restored": snapshots_restored,
        "test_duration_ms": summarize(durations),
        "create_step_ms": summarize(create_step_ms),
        "slowest_tests": slowest,
        "host_metrics": host_metrics,
        "errors": errors[:10],
        "tests": tests,
    }
    if res.returncode != 0:
        result["stderr_tail"] = res.stderr[-2000:]
    print(
        "[%s] exit=%d status=%s wall=%.2fs runs=%d (%s) created=%d restored=%d med=%.0fms p95=%.0fms max=%.0fms swap_delta=%.1fMiB qemu_rss_max=%.0fMiB"
        % (
            label,
            res.returncode,
            summary_status,
            wall_s,
            len(tests),
            by_status,
            snapshots_created,
            snapshots_restored,
            result["test_duration_ms"].get("median") or 0,
            result["test_duration_ms"].get("p95") or 0,
            result["test_duration_ms"].get("max") or 0,
            host_metrics["swap_delta_mib"],
            host_metrics["qemu_rss_mib"].get("max") or 0,
        ),
        flush=True,
    )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--warm-runs", type=int, default=3)
    parser.add_argument("--cold", action="store_true", default=True)
    parser.add_argument("--no-cold", dest="cold", action="store_false")
    parser.add_argument("--cold-first", action="store_true", default=False)
    args = parser.parse_args()

    meta = collect_metadata(args.cli, args.emilia_root)
    runs = []
    post_cold_cache = None
    if args.cold_first:
        print("Clearing snapshot cache for cold-first baseline...", flush=True)
        run_cmd([str(args.cli), "cache", "clear", "--root", str(args.emilia_root)])
        print(run_cmd(["df", "-h", str(args.emilia_root)]).stdout.strip(), flush=True)
        runs.append(run_suite(args.cli, args.emilia_root, "cold-1"))
        post_cold_cache = json.loads(
            run_cmd([str(args.cli), "cache", "stats", "--root", str(args.emilia_root)]).stdout
        )
        print("Post-cold snapshot_count:", post_cold_cache.get("snapshot_count"), flush=True)
        for i in range(args.warm_runs):
            runs.append(run_suite(args.cli, args.emilia_root, "warm-%d" % (i + 1)))
    else:
        for i in range(args.warm_runs):
            runs.append(run_suite(args.cli, args.emilia_root, "warm-%d" % (i + 1)))

        if args.cold:
            print("Clearing snapshot cache for cold baseline...", flush=True)
            run_cmd([str(args.cli), "cache", "clear", "--root", str(args.emilia_root)])
            df_after_clear = run_cmd(["df", "-h", str(args.emilia_root)]).stdout.strip()
            print(df_after_clear, flush=True)
            runs.append(run_suite(args.cli, args.emilia_root, "cold-1"))
            post_cold_cache = json.loads(
                run_cmd([str(args.cli), "cache", "stats", "--root", str(args.emilia_root)]).stdout
            )
            runs.append(run_suite(args.cli, args.emilia_root, "warm-post-cold"))

    warm_walls = [r["wall_s"] for r in runs if r["label"].startswith("warm")]
    out = {
        "metadata": meta,
        "summary": {
            "warm_wall_s": summarize(warm_walls),
            "cold_wall_s": next((r["wall_s"] for r in runs if r["label"] == "cold-1"), None),
        },
        "post_cold_cache_stats": post_cold_cache,
        "runs": runs,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2))
    print("Saved baseline to %s" % args.out, flush=True)


if __name__ == "__main__":
    main()
