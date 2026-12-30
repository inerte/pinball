#!/usr/bin/env python3
"""Controlled infrastructure microbenchmarks (Benchmarks A, B, C + QEMU sub-steps)."""
import argparse
import hashlib
import json
import os
import resource
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "microbench.json"
NODE_HELPER = Path(__file__).resolve().parent / "microbench_cdp.mjs"


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] if f == c else s[f] * (c - k) + s[c] * (k - f)


def summarize(vals):
    if not vals:
        return {"count": 0}
    return {
        "count": len(vals),
        "min_ms": round(min(vals), 2),
        "median_ms": round(statistics.median(vals), 2),
        "p95_ms": round(pct(vals, 95), 2),
        "max_ms": round(max(vals), 2),
        "mean_ms": round(statistics.mean(vals), 2),
    }


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_snapshot(emilia_root, branch_name, project_name):
    snap_root = emilia_root / ".pinball" / "snapshots"
    for meta_path in snap_root.rglob("metadata.json"):
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            continue
        if meta.get("name") == branch_name and meta.get("fingerprints", {}).get("project") == project_name:
            return meta_path.parent, meta
    raise RuntimeError("Snapshot not found: %s [%s]" % (branch_name, project_name))


def qmp_send(f, name, **args):
    f.write((json.dumps({"execute": name, "arguments": args}) + "\n").encode())
    f.flush()
    while True:
        raw = f.readline()
        if not raw:
            raise RuntimeError("QMP closed during " + name)
        resp = json.loads(raw)
        if "error" in resp:
            raise RuntimeError("%s: %s" % (name, resp["error"]))
        if "return" in resp:
            return resp["return"]


def qmp_wait_migration_event(f, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = f.readline()
        if not raw:
            raise RuntimeError("QMP closed during migration")
        msg = json.loads(raw)
        if msg.get("event") == "MIGRATION":
            status = msg.get("data", {}).get("status")
            if status == "completed":
                return status
            if status in ("failed", "cancelled"):
                raise RuntimeError("Migration " + str(msg))
    raise TimeoutError("Timed out waiting for MIGRATION event")


def get_rss_kib(pid):
    out = subprocess.check_output(["ps", "-o", "rss=,vsz=", "-p", str(pid)], text=True).strip()
    if not out:
        return None, None
    parts = out.split()
    return int(parts[0]), int(parts[1])


def get_footprint_line(pid):
    res = subprocess.run(["footprint", str(pid)], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        if "Footprint:" in line:
            return line.strip()
    return None


def run_restore_once(
    guest_dir,
    snapshot_dir,
    poll_s=0.025,
    event_driven=False,
    use_cp_overlay=False,
    template_overlay=None,
    extra_qemu_args=(),
    kill_mode="sigterm",
    run_node_mode=None,
    device_json=None,
    browser_version="156.0.8078.159",
    measure_mem=False,
    do_digest_disk=True,
    emilia_root=None,
):
    backing = snapshot_dir / "disk.qcow2"
    vmstate = snapshot_dir / "vmstate.bin"
    ram_path = snapshot_dir / "ram.bin"
    res = {}
    t_total0 = time.perf_counter()

    if do_digest_disk:
        t0 = time.perf_counter()
        _ = digest(backing)
        res["digest_disk_ms"] = (time.perf_counter() - t0) * 1000.0
    else:
        t0 = time.perf_counter()
        _ = backing.stat()
        res["stat_disk_ms"] = (time.perf_counter() - t0) * 1000.0

    with tempfile.TemporaryDirectory(prefix="pb-mb-") as tmp:
        tmp_path = Path(tmp)
        overlay = tmp_path / "disk.qcow2"
        t0 = time.perf_counter()
        if use_cp_overlay and template_overlay is not None:
            subprocess.run(["cp", "-c", str(template_overlay), str(overlay)], check=True)
        else:
            subprocess.run(
                ["qemu-img", "create", "-f", "qcow2", "-b", str(backing), "-F", "qcow2", str(overlay)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        res["overlay_ms"] = (time.perf_counter() - t0) * 1000.0

        cdp_port = free_port()
        http_port = free_port()
        while http_port == cdp_port:
            http_port = free_port()
        qmp = tmp_path / "qmp"
        forwards = "hostfwd=tcp:127.0.0.1:%d-10.0.2.15:9223,hostfwd=tcp:127.0.0.1:%d-10.0.2.15:8080" % (cdp_port, http_port)
        cmd = [
            "qemu-system-aarch64",
            "-machine", "virt-11.2,gic-version=3,memory-backend=mem0",
            "-accel", "hvf", "-cpu", "host",
            "-m", "2048",
            "-object", "memory-backend-file,id=mem0,size=2048M,mem-path=%s,share=off" % ram_path,
            "-smp", "2",
            "-display", "none",
            "-serial", "file:%s/serial" % tmp_path,
            "-incoming", "defer",
            "-kernel", str(guest_dir / "vmlinuz"),
            "-initrd", str(guest_dir / "initrd"),
            "-append", "console=ttyAMA0 rdinit=/pinball-init quiet",
            "-blockdev", "driver=qcow2,node-name=disk,file.driver=file,file.filename=%s" % overlay,
            "-device", "virtio-blk-device,drive=disk",
            "-device", "virtio-net-device,netdev=net",
            "-netdev", "user,id=net,restrict=on," + forwards,
            "-qmp", "unix:%s,server=on,wait=off" % qmp,
            *extra_qemu_args,
        ]
        log = tempfile.TemporaryFile()
        t_proc0 = time.perf_counter()
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            sock = socket.socket(socket.AF_UNIX)
            deadline = time.monotonic() + 10
            qmp_polls = 0
            while True:
                qmp_polls += 1
                try:
                    sock.connect(str(qmp))
                    break
                except (ConnectionRefusedError, FileNotFoundError):
                    if proc.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace")[-1000:])
                    if time.monotonic() >= deadline:
                        raise TimeoutError("QMP timeout")
                    time.sleep(poll_s)
            sock.settimeout(30)
            f = sock.makefile("rwb")
            json.loads(f.readline())
            qmp_send(f, "qmp_capabilities")
            res["qemu_start_ms"] = (time.perf_counter() - t_proc0) * 1000.0
            res["qmp_polls"] = qmp_polls

            t0 = time.perf_counter()
            caps = [{"capability": "x-ignore-shared", "state": True}]
            if event_driven:
                caps.append({"capability": "events", "state": True})
            qmp_send(f, "migrate-set-capabilities", capabilities=caps)
            qmp_send(f, "migrate-incoming", channels=[{"channel-type": "main", "addr": {"transport": "file", "filename": str(vmstate), "offset": 0}}])
            if event_driven:
                qmp_wait_migration_event(f)
                res["mig_polls"] = 0
            else:
                mig_polls = 0
                while True:
                    mig_polls += 1
                    info = qmp_send(f, "query-migrate")
                    if info.get("status") == "completed":
                        break
                    if info.get("status") in ("failed", "cancelled"):
                        raise RuntimeError(str(info))
                    time.sleep(poll_s)
                res["mig_polls"] = mig_polls
            res["load_state_ms"] = (time.perf_counter() - t0) * 1000.0

            t0 = time.perf_counter()
            qmp_send(f, "cont")
            res["cont_ms"] = (time.perf_counter() - t0) * 1000.0
            res["vm_ready_ms"] = (time.perf_counter() - t_total0) * 1000.0

            if measure_mem:
                rss, vsz = get_rss_kib(proc.pid)
                res["rss_before_browser_mib"] = round(rss / 1024.0, 2) if rss else None
                res["footprint_before_browser"] = get_footprint_line(proc.pid)

            if run_node_mode:
                node_cmd = [
                    "node", str(NODE_HELPER), run_node_mode,
                    "http://127.0.0.1:%d" % cdp_port,
                    "http://127.0.0.1:%d" % http_port,
                    browser_version,
                    json.dumps(device_json) if device_json else "",
                    str(emilia_root) if emilia_root else str(DEFAULT_EMILIA_ROOT),
                ]
                t0 = time.perf_counter()
                nr = subprocess.run(node_cmd, text=True, capture_output=True, check=False)
                res["node_total_ms"] = (time.perf_counter() - t0) * 1000.0
                if nr.returncode != 0:
                    raise RuntimeError("node helper failed: %s %s" % (nr.stdout, nr.stderr))
                res["node_detail"] = json.loads(nr.stdout.strip().splitlines()[-1])
                if measure_mem:
                    rss, vsz = get_rss_kib(proc.pid)
                    res["rss_after_browser_mib"] = round(rss / 1024.0, 2) if rss else None
                    res["footprint_after_browser"] = get_footprint_line(proc.pid)

            t0 = time.perf_counter()
            if kill_mode == "sigkill":
                proc.kill()
            else:
                proc.terminate()
            _, status, rusage = os.wait4(proc.pid, 0)
            res["dispose_ms"] = (time.perf_counter() - t0) * 1000.0
            res["qemu_minflt"] = rusage.ru_minflt
            res["qemu_majflt"] = rusage.ru_majflt
            res["qemu_maxrss_bytes"] = rusage.ru_maxrss
            res["qemu_utime_ms"] = round(rusage.ru_utime * 1000.0, 2)
            res["qemu_stime_ms"] = round(rusage.ru_stime * 1000.0, 2)
            f.close()
            sock.close()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            log.close()

    res["total_ms"] = (time.perf_counter() - t_total0) * 1000.0
    return res


def bench_series(label, n, fn):
    samples = []
    for i in range(n):
        samples.append(fn(i))
    keys = [
        "digest_disk_ms", "stat_disk_ms", "overlay_ms", "qemu_start_ms",
        "load_state_ms", "cont_ms", "vm_ready_ms", "node_total_ms",
        "dispose_ms", "total_ms", "qemu_minflt", "qemu_majflt",
        "qemu_utime_ms", "qemu_stime_ms",
    ]
    summary = {}
    for k in keys:
        vals = [s[k] for s in samples if k in s and s[k] is not None]
        if vals:
            summary[k] = summarize(vals)
    if any("node_detail" in s for s in samples):
        nd = {}
        for k in ("version_check_ms", "cdp_connect_ms", "emulate_device_ms", "ready_check_ms", "assertion_ms", "browser_close_ms"):
            vals = [s["node_detail"][k] for s in samples if "node_detail" in s and k in s["node_detail"]]
            if vals:
                nd[k] = summarize(vals)
        summary["node_detail"] = nd
    print("[%s] n=%d total_med=%.1fms (vm_ready=%.1f, start=%.1f, load=%.1f, overlay=%.1f, dispose=%.1f)" % (
        label, n,
        summary.get("total_ms", {}).get("median_ms", 0),
        summary.get("vm_ready_ms", {}).get("median_ms", 0),
        summary.get("qemu_start_ms", {}).get("median_ms", 0),
        summary.get("load_state_ms", {}).get("median_ms", 0),
        summary.get("overlay_ms", {}).get("median_ms", 0),
        summary.get("dispose_ms", {}).get("median_ms", 0),
    ), flush=True)
    return {"label": label, "n": n, "summary": summary, "samples": samples}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    guest_dir = args.emilia_root / ".pinball" / "managed-environment"
    guest_json = json.loads((guest_dir / "guest.json").read_text())
    browser_version = guest_json["browser_version"]

    dc_snap, dc_meta = find_snapshot(args.emilia_root, "Signed in with onboarding skipped", "chromium-light-desktop-chrome")
    ip_snap, ip_meta = find_snapshot(args.emilia_root, "Signed in with onboarding skipped", "chromium-light-iphone-15")
    print("Desktop Chrome snapshot:", dc_snap)
    print("iPhone 15 snapshot:", ip_snap)

    # Pre-create a template overlay for cp -c comparison
    template_dir = tempfile.TemporaryDirectory(prefix="pb-tmpl-")
    template_overlay = Path(template_dir.name) / "template.qcow2"
    subprocess.run(
        ["qemu-img", "create", "-f", "qcow2", "-b", str(dc_snap / "disk.qcow2"), "-F", "qcow2", str(template_overlay)],
        check=True, stdout=subprocess.DEVNULL,
    )

    # Warm up once
    run_restore_once(guest_dir, dc_snap, browser_version=browser_version)

    results = {
        "desktop_snapshot": str(dc_snap),
        "iphone_snapshot": str(ip_snap),
        "disk_qcow2_bytes": (dc_snap / "disk.qcow2").stat().st_size,
        "vmstate_bin_bytes": (dc_snap / "vmstate.bin").stat().st_size,
        "ram_bin_bytes": (dc_snap / "ram.bin").stat().st_size,
        "benchmarks": {},
    }

    n = args.samples
    # A1: Current baseline restore + discard
    results["benchmarks"]["A_current"] = bench_series(
        "A_current", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.025, event_driven=False, do_digest_disk=True, kill_mode="sigterm", measure_mem=True),
    )
    # A2: Skip disk digest (stat only) + 2ms poll + QMP MIGRATION event + cp -c overlay + SIGKILL
    results["benchmarks"]["A_fast_all"] = bench_series(
        "A_fast_all", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.002, event_driven=True, use_cp_overlay=True, template_overlay=template_overlay, do_digest_disk=False, kill_mode="sigkill"),
    )
    # A3: Isolate -nodefaults -no-user-config
    results["benchmarks"]["A_fast_nodefaults"] = bench_series(
        "A_fast_nodefaults", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.002, event_driven=True, use_cp_overlay=True, template_overlay=template_overlay, do_digest_disk=False, kill_mode="sigkill", extra_qemu_args=("-nodefaults", "-no-user-config")),
    )
    # A4: Isolate polling vs event-driven alone
    results["benchmarks"]["A_poll_2ms_only"] = bench_series(
        "A_poll_2ms_only", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.002, event_driven=False, do_digest_disk=False, kill_mode="sigterm"),
    )
    # B: Restore + CDP reconnect + 1 real browser assertion + discard (Desktop Chrome)
    results["benchmarks"]["B_desktop_cdp_assert"] = bench_series(
        "B_desktop_cdp_assert", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.025, event_driven=False, do_digest_disk=True, kill_mode="sigterm", run_node_mode="bench-b", browser_version=browser_version, measure_mem=True),
    )
    # B_fast: Fast VM restore + CDP reconnect + assertion
    results["benchmarks"]["B_desktop_fast"] = bench_series(
        "B_desktop_fast", n,
        lambda _: run_restore_once(guest_dir, dc_snap, poll_s=0.002, event_driven=True, use_cp_overlay=True, template_overlay=template_overlay, do_digest_disk=False, kill_mode="sigkill", run_node_mode="bench-b", browser_version=browser_version),
    )
    # Probe: Does iPhone 15 snapshot ALREADY preserve viewport/touch/UA across restore?
    iphone_device = {
        "viewport": {"width": 393, "height": 659},
        "screen": {"width": 393, "height": 852},
        "deviceScaleFactor": 3,
        "isMobile": True,
        "hasTouch": True,
        "userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1",
        "colorScheme": "light",
    }
    probe = run_restore_once(
        guest_dir, ip_snap, poll_s=0.002, event_driven=True, do_digest_disk=False,
        kill_mode="sigkill", run_node_mode="probe-device", device_json=iphone_device,
        browser_version=browser_version,
    )
    results["iphone_device_probe"] = probe.get("node_detail")
    print("iPhone 15 device state BEFORE CDP overrides:", json.dumps(probe.get("node_detail", {}).get("device_state_before_overrides")), flush=True)

    template_dir.cleanup()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2))
    print("Saved microbench results to %s" % args.out, flush=True)


if __name__ == "__main__":
    main()
