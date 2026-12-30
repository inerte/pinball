#!/usr/bin/env python3
"""Benchmark C: Pinball generated execution vs handwritten Playwright on the exact same snapshot."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import microbench  # noqa: E402

PINBALL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EMILIA_ROOT = Path(os.environ["PINBALL_BENCH_PROJECT"]) if os.environ.get("PINBALL_BENCH_PROJECT") else None
DEFAULT_CLI = PINBALL_ROOT / "target" / "release" / "pinball"
DEFAULT_OUT = PINBALL_ROOT / "perf" / "artifacts" / "microbench_c.json"
HELPER = Path(__file__).resolve().parent / "microbench_c.mjs"


def run_pinball_test(cli, emilia_root, test_file, test_filter=None):
    cmd = [str(cli), "run", test_file, "--root", str(emilia_root), "--device", "Desktop Chrome", "--json"]
    if test_filter:
        cmd.extend(["--test", test_filter])
    with tempfile.TemporaryDirectory(prefix="pb-mbc-trace-") as trace_dir:
        env = os.environ.copy()
        env["PINBALL_TRACE_DIR"] = trace_dir
        t0 = time.perf_counter()
        res = subprocess.run(cmd, env=env, text=True, capture_output=True, check=False)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        if res.returncode != 0:
            raise RuntimeError("Pinball run failed: %s\n%s" % (res.stdout[-800:], res.stderr[-800:]))
        test_ms = None
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "test":
                test_ms = ev.get("duration_ms")
        # Extract actual snapshot.restore, worker.dispose, and test.total spans from PINBALL_TRACE_DIR.
        trace_total_ms = 0.0
        restore_ms = 0.0
        dispose_ms = 0.0
        for p in sorted(Path(trace_dir).glob("node-*.jsonl")):
            for line in p.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                dur_ms = ev.get("dur_us", 0) / 1000.0
                name = ev.get("name")
                if name == "test.total":
                    trace_total_ms += dur_ms
                elif name == "snapshot.restore":
                    restore_ms += dur_ms
                elif name == "worker.dispose":
                    dispose_ms += dur_ms
    base_ms = trace_total_ms if trace_total_ms > 0 else (test_ms or 0.0)
    body_ms = max(0.0, base_ms - restore_ms - dispose_ms) if base_ms > 0 else None
    return {
        "wall_ms": round(wall_ms, 2),
        "test_ms": round(base_ms, 2) if base_ms > 0 else test_ms,
        "restore_ms": round(restore_ms, 2),
        "dispose_ms": round(dispose_ms, 2),
        "scenario_body_ms": round(body_ms, 2) if body_ms is not None else None,
    }


def run_handwritten(guest_dir, snap_dir, emilia_root, scenario):
    import socket, tempfile
    backing = snap_dir / "disk.qcow2"
    vmstate = snap_dir / "vmstate.bin"
    ram_path = snap_dir / "ram.bin"
    with tempfile.TemporaryDirectory(prefix="pb-mbc-") as tmp:
        tmp_path = Path(tmp)
        overlay = tmp_path / "disk.qcow2"
        subprocess.run(
            ["qemu-img", "create", "-f", "qcow2", "-b", str(backing), "-F", "qcow2", str(overlay)],
            check=True, stdout=subprocess.DEVNULL,
        )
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
        try:
            sock = socket.socket(socket.AF_UNIX)
            deadline = time.monotonic() + 10
            while True:
                try:
                    sock.connect(str(qmp))
                    break
                except (ConnectionRefusedError, FileNotFoundError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("QMP timeout")
                    time.sleep(0.005)
            sock.settimeout(30)
            f = sock.makefile("rwb")
            json.loads(f.readline())
            microbench.qmp_send(f, "qmp_capabilities")
            microbench.qmp_send(f, "migrate-set-capabilities", capabilities=[{"capability": "x-ignore-shared", "state": True}, {"capability": "events", "state": True}])
            microbench.qmp_send(f, "migrate-incoming", channels=[{"channel-type": "main", "addr": {"transport": "file", "filename": str(vmstate), "offset": 0}}])
            microbench.qmp_wait_migration_event(f)
            microbench.qmp_send(f, "cont")
            vm_ready_ms = (time.perf_counter() - t0) * 1000.0
            nr = subprocess.run(
                ["node", str(HELPER), scenario, "http://127.0.0.1:%d" % cdp_port, "http://127.0.0.1:%d" % http_port, str(emilia_root)],
                text=True, capture_output=True, check=False,
            )
            if nr.returncode != 0:
                raise RuntimeError("handwritten failed (%s): %s %s" % (scenario, nr.stdout, nr.stderr))
            detail = json.loads(nr.stdout.strip().splitlines()[-1])
            detail["vm_ready_ms"] = round(vm_ready_ms, 2)
            f.close()
            sock.close()
            return detail
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            log.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emilia-root", "--project", dest="emilia_root", type=Path, default=DEFAULT_EMILIA_ROOT, required=DEFAULT_EMILIA_ROOT is None)
    parser.add_argument("--cli", type=Path, default=DEFAULT_CLI)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    guest_dir = args.emilia_root / ".pinball" / "managed-environment"
    snap_dir, _ = microbench.find_snapshot(args.emilia_root, "Signed in with onboarding skipped", "chromium-light-desktop-chrome")
    n = args.samples
    out = {"samples": n, "results": {}}

    for label, fn in [
        ("pinball_chat_seeded", lambda: run_pinball_test(args.cli, args.emilia_root, "tests/chat.pinball", "Seeded chat history")),
        ("handwritten_chat_seeded", lambda: run_handwritten(guest_dir, snap_dir, args.emilia_root, "chat-seeded")),
        ("handwritten_chat_seeded_batched", lambda: run_handwritten(guest_dir, snap_dir, args.emilia_root, "chat-seeded-batched")),
        ("pinball_navigation", lambda: run_pinball_test(args.cli, args.emilia_root, "tests/navigation.pinball")),
        ("handwritten_navigation", lambda: run_handwritten(guest_dir, snap_dir, args.emilia_root, "navigation")),
        ("handwritten_navigation_batched", lambda: run_handwritten(guest_dir, snap_dir, args.emilia_root, "navigation-batched")),
    ]:
        items = [fn() for _ in range(n)]
        key = "scenario_body_ms" if label.startswith("pinball_") else "scenario_ms"
        vals = [x[key] for x in items if x.get(key) is not None]
        out["results"][label] = {"summary": microbench.summarize(vals), "samples": items}
        print("[%s] %s med=%.1fms p95=%.1fms" % (label, key, out["results"][label]["summary"]["median_ms"], out["results"][label]["summary"]["p95_ms"]), flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2))
    print("Saved Benchmark C to %s" % args.out, flush=True)


if __name__ == "__main__":
    main()
