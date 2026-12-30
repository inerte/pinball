#!/usr/bin/env python3
"""Section 6 experiment: prewarmed environment pool coordinator vs on-demand restore."""
import argparse
import collections
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline  # noqa: E402
import microbench  # noqa: E402

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "prewarm_experiment.json"
NODE_HELPER = Path(__file__).resolve().parent / "microbench_cdp.mjs"


def load_workload(emilia_root, limit=24):
    # Discover all cached snapshot dirs mapped by (branch_name, project)
    snap_root = emilia_root / ".pinball" / "snapshots"
    snaps = {}
    for meta_path in snap_root.rglob("metadata.json"):
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            continue
        key = (meta.get("name"), meta.get("fingerprints", {}).get("project"))
        snaps[key] = meta_path.parent

    # Use Emilia's compiled pinball-ir.json if available to mirror real snapshot frequencies
    ir_files = sorted((emilia_root / ".pinball").glob("run-*/pinball-ir.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    seq = []
    if ir_files:
        ir = json.loads(ir_files[0].read_text())
        for test in ir.get("tests", []):
            ancs = test.get("ancestors", [])
            if not ancs:
                continue
            parent = ancs[-1]
            for env in test.get("environments", []):
                dev = env.get("device") or ""
                proj = "chromium-%s-%s" % (env.get("appearance", "light"), dev.lower().replace(" ", "-"))
                if (parent, proj) in snaps:
                    seq.append((parent, proj, snaps[(parent, proj)]))
    if not seq:
        # Fallback to any cached Desktop Chrome snapshots
        for (name, proj), path in sorted(snaps.items()):
            seq.append((name, proj, path))
    # Evenly sample across full sequence to mirror mixed branch/device distribution
    if len(seq) > limit:
        step = len(seq) / float(limit)
        seq = [seq[int(i * step)] for i in range(limit)]
    return seq[:limit]


def spawn_ready_vm(guest_dir, snap_dir, template_cache, lock):
    """Create overlay via APFS template clone, launch QEMU, load state via QMP events, cont."""
    backing = snap_dir / "disk.qcow2"
    vmstate = snap_dir / "vmstate.bin"
    ram_path = snap_dir / "ram.bin"
    with lock:
        tmpl = template_cache.get(snap_dir)
        if tmpl is None or not tmpl.is_file():
            tmpl = snap_dir / "overlay-template.qcow2"
            if not tmpl.is_file():
                subprocess.run(
                    ["qemu-img", "create", "-f", "qcow2", "-b", str(backing), "-F", "qcow2", str(tmpl)],
                    check=True, stdout=subprocess.DEVNULL,
                )
            template_cache[snap_dir] = tmpl

    tmp = tempfile.TemporaryDirectory(prefix="pb-pw-")
    tmp_path = Path(tmp.name)
    overlay = tmp_path / "disk.qcow2"
    subprocess.run(["cp", "-c", str(tmpl), str(overlay)], check=True)

    cdp_port = microbench.free_port()
    http_port = microbench.free_port()
    while http_port == cdp_port:
        http_port = microbench.free_port()
    qmp = tmp_path / "qmp"
    forwards = "hostfwd=tcp:127.0.0.1:%d-10.0.2.15:9223,hostfwd=tcp:127.0.0.1:%d-10.0.2.15:8080" % (cdp_port, http_port)
    cmd = [
        "qemu-system-aarch64",
        "-machine", "virt-11.2,gic-version=3,memory-backend=mem0",
        "-accel", "hvf", "-cpu", "host",
        "-m", "2048",
        "-object", "memory-backend-file,id=mem0,size=2048M,mem-path=%s,share=off" % ram_path,
        "-smp", "2", "-display", "none",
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
    ]
    log = tempfile.TemporaryFile()
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    sock = None
    f = None
    try:
        sock = socket.socket(socket.AF_UNIX)
        deadline = time.monotonic() + 15
        delay = 0.002
        while True:
            try:
                sock.connect(str(qmp))
                break
            except (ConnectionRefusedError, FileNotFoundError):
                if proc.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read().decode(errors="replace")[-1000:])
                if time.monotonic() >= deadline:
                    raise TimeoutError("QMP timeout")
                time.sleep(delay)
                delay = min(0.01, delay * 1.5)
        sock.settimeout(30)
        f = sock.makefile("rwb")
        json.loads(f.readline())
        microbench.qmp_send(f, "qmp_capabilities")
        microbench.qmp_send(f, "migrate-set-capabilities", capabilities=[{"capability": "x-ignore-shared", "state": True}, {"capability": "events", "state": True}])
        microbench.qmp_send(f, "migrate-incoming", channels=[{"channel-type": "main", "addr": {"transport": "file", "filename": str(vmstate), "offset": 0}}])
        microbench.qmp_wait_migration_event(f)
        microbench.qmp_send(f, "cont")
        restore_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "proc": proc, "sock": sock, "f": f, "log": log, "tmp": tmp,
            "cdp_port": cdp_port, "http_port": http_port, "restore_ms": restore_ms,
        }
    except BaseException:
        if f:
            f.close()
        if sock:
            sock.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        log.close()
        tmp.cleanup()
        raise


def destroy_vm(vm):
    try:
        if vm["f"]:
            vm["f"].close()
        if vm["sock"]:
            vm["sock"].close()
    except OSError:
        pass
    try:
        if vm["proc"].poll() is None:
            vm["proc"].kill()
            vm["proc"].wait(timeout=5)
    except Exception:
        pass
    try:
        vm["log"].close()
    except Exception:
        pass
    try:
        vm["tmp"].cleanup()
    except Exception:
        pass


def run_browser_step(vm, browser_version, emilia_root):
    # Note: use mode "bench-b" (connectOverCDP + ready_check + real body innerText assertion)
    t0 = time.perf_counter()
    res = subprocess.run(
        [
            "node", str(NODE_HELPER), "bench-b",
            "http://127.0.0.1:%d" % vm["cdp_port"],
            "http://127.0.0.1:%d" % vm["http_port"],
            browser_version, "", str(emilia_root),
        ],
        text=True, capture_output=True, check=False,
    )
    ms = (time.perf_counter() - t0) * 1000.0
    if res.returncode != 0:
        raise RuntimeError("node bench-b failed: %s %s" % (res.stdout[-500:], res.stderr[-500:]))
    return ms, json.loads(res.stdout.strip().splitlines()[-1])


def run_experiment(label, guest_dir, workload, workers, pool_size, async_dispose, browser_version, emilia_root):
    sampler = baseline.HostSampler(interval=0.25)
    sampler.start()
    t_wall0 = time.perf_counter()

    template_cache = {}
    tmpl_lock = threading.Lock()
    wait_ms_list = []
    restore_cost_ms = []
    browser_ms_list = []
    errors = []
    stats_lock = threading.Lock()

    dispose_q = queue.Queue()
    stop_dispose = object()

    def disposer():
        while True:
            item = dispose_q.get()
            if item is stop_dispose:
                break
            destroy_vm(item)

    dispose_threads = []
    if async_dispose:
        for _ in range(2):
            t = threading.Thread(target=disposer, daemon=True)
            t.start()
            dispose_threads.append(t)

    # Prewarmer maintains up to `pool_size` ready VMs ordered by upcoming workload indices
    task_q = queue.Queue()
    for idx, item in enumerate(workload):
        task_q.put((idx, item))

    prewarm_slots = {}
    prewarm_cond = threading.Condition()
    next_to_prewarm = [0]
    done_prewarm = [False]

    def prewarmer():
        while True:
            with prewarm_cond:
                while len(prewarm_slots) >= pool_size and next_to_prewarm[0] < len(workload):
                    prewarm_cond.wait(timeout=0.05)
                if next_to_prewarm[0] >= len(workload):
                    done_prewarm[0] = True
                    prewarm_cond.notify_all()
                    return
                idx = next_to_prewarm[0]
                next_to_prewarm[0] += 1
            _, _, snap_dir = workload[idx]
            try:
                vm = spawn_ready_vm(guest_dir, snap_dir, template_cache, tmpl_lock)
                with stats_lock:
                    restore_cost_ms.append(vm["restore_ms"])
            except Exception as exc:
                vm = exc
            with prewarm_cond:
                prewarm_slots[idx] = vm
                prewarm_cond.notify_all()

    prewarm_threads = []
    if pool_size > 0:
        for _ in range(min(pool_size, 4)):
            t = threading.Thread(target=prewarmer, daemon=True)
            t.start()
            prewarm_threads.append(t)

    def worker():
        while True:
            try:
                idx, (name, proj, snap_dir) = task_q.get_nowait()
            except queue.Empty:
                return
            t_wait0 = time.perf_counter()
            vm = None
            try:
                if pool_size > 0:
                    with prewarm_cond:
                        while idx not in prewarm_slots:
                            prewarm_cond.wait(timeout=0.05)
                        vm = prewarm_slots.pop(idx)
                        prewarm_cond.notify_all()
                    if isinstance(vm, Exception):
                        raise vm
                else:
                    vm = spawn_ready_vm(guest_dir, snap_dir, template_cache, tmpl_lock)
                    with stats_lock:
                        restore_cost_ms.append(vm["restore_ms"])
                wait_ms = (time.perf_counter() - t_wait0) * 1000.0
                b_ms, _ = run_browser_step(vm, browser_version, emilia_root)
                with stats_lock:
                    wait_ms_list.append(wait_ms)
                    browser_ms_list.append(b_ms)
            except Exception as exc:
                with stats_lock:
                    errors.append("%s[%s]: %s" % (name, proj, exc))
            finally:
                if vm is not None and not isinstance(vm, Exception):
                    if async_dispose:
                        dispose_q.put(vm)
                    else:
                        destroy_vm(vm)

    wt = [threading.Thread(target=worker) for _ in range(workers)]
    for t in wt:
        t.start()
    for t in wt:
        t.join()
    for t in prewarm_threads:
        t.join(timeout=10)
    if async_dispose:
        for _ in dispose_threads:
            dispose_q.put(stop_dispose)
        for t in dispose_threads:
            t.join(timeout=10)

    wall_s = time.perf_counter() - t_wall0
    hm = sampler.stop()
    res = {
        "label": label,
        "workers": workers,
        "pool_size": pool_size,
        "async_dispose": async_dispose,
        "workload_len": len(workload),
        "completed": len(wait_ms_list),
        "errors": errors[:10],
        "wall_s": round(wall_s, 3),
        "tests_per_sec": round(len(wait_ms_list) / wall_s, 2) if wall_s > 0 else 0,
        "interactive_wait_ms": microbench.summarize(wait_ms_list),
        "total_restore_cost_ms": microbench.summarize(restore_cost_ms),
        "browser_step_ms": microbench.summarize(browser_ms_list),
        "host_metrics": hm,
    }
    print(
        "[%s] wall=%.2fs %d/%d wait_med=%.1fms wait_p95=%.1fms restore_cost_med=%.1fms qemu_max=%d rss_max=%.0fMiB cpu_med=%.0f%% swap_d=%.1fMiB errs=%d"
        % (
            label, wall_s, len(wait_ms_list), len(workload),
            res["interactive_wait_ms"].get("median_ms", 0),
            res["interactive_wait_ms"].get("p95_ms", 0),
            res["total_restore_cost_ms"].get("median_ms", 0),
            hm["qemu_count_max"],
            hm["qemu_rss_mib"].get("max") or 0,
            hm["total_tracked_cpu_pct"].get("median") or 0,
            hm["swap_delta_mib"],
            len(errors),
        ),
        flush=True,
    )
    return res


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--limit", type=int, default=24)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    guest_dir = args.emilia_root / ".pinball" / "managed-environment"
    browser_version = json.loads((guest_dir / "guest.json").read_text())["browser_version"]
    workload = load_workload(args.emilia_root, limit=args.limit)
    print("Loaded %d-test workload from Emilia snapshots" % len(workload), flush=True)

    runs = [
        run_experiment("ondemand_w6_sync", guest_dir, workload, workers=6, pool_size=0, async_dispose=False, browser_version=browser_version, emilia_root=args.emilia_root),
        run_experiment("prewarm_p2_w6_async", guest_dir, workload, workers=6, pool_size=2, async_dispose=True, browser_version=browser_version, emilia_root=args.emilia_root),
        run_experiment("prewarm_p4_w6_async", guest_dir, workload, workers=6, pool_size=4, async_dispose=True, browser_version=browser_version, emilia_root=args.emilia_root),
        run_experiment("ondemand_w8_sync", guest_dir, workload, workers=8, pool_size=0, async_dispose=False, browser_version=browser_version, emilia_root=args.emilia_root),
        run_experiment("prewarm_p4_w8_async", guest_dir, workload, workers=8, pool_size=4, async_dispose=True, browser_version=browser_version, emilia_root=args.emilia_root),
    ]
    summary = {
        "prewarm_p4_wait_med_ms": next((r["interactive_wait_ms"].get("median_ms") for r in runs if r["label"] == "prewarm_p4_w8_async"), None),
        "ondemand_w8_wait_med_ms": next((r["interactive_wait_ms"].get("median_ms") for r in runs if r["label"] == "ondemand_w8_sync"), None),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"summary": summary, "runs": runs}, indent=2))
    print("Saved prewarm experiment to %s" % args.out, flush=True)


if __name__ == "__main__":
    main()
