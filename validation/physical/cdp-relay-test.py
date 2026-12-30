#!/usr/bin/env python3
"""Behavioral integration test for runtime/managed/cdp-relay.py (Python 3.9+)."""
import concurrent.futures
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
RELAY_SCRIPT = ROOT / "runtime" / "managed" / "cdp-relay.py"
BACKEND_HOST = "127.0.0.1"


def pick_free_port(host="127.0.0.1"):
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, 0))
        return probe.getsockname()[1]
    finally:
        probe.close()


def recv_exact(sock, size):
    chunks = []
    remaining = size
    while remaining > 0:
        data = sock.recv(remaining)
        if not data:
            break
        chunks.append(data)
        remaining -= len(data)
    return b"".join(chunks)


def wait_for_relay(relay_port, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            sock = socket.create_connection((BACKEND_HOST, relay_port), timeout=0.25)
            sock.close()
            return
        except OSError as exc:
            last_err = exc
            time.sleep(0.05)
    raise RuntimeError("Relay did not listen on %s:%d: %s" % (BACKEND_HOST, relay_port, last_err))


class MockBackend:
    def __init__(self, backend_port):
        self.backend_port = backend_port
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((BACKEND_HOST, backend_port))
        self.server.listen(16)
        self.server.settimeout(0.2)
        self.stop_event = threading.Event()
        self.client_eof_seen = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.server.close()
        self.thread.join(timeout=2.0)

    def _serve(self):
        workers = []
        while not self.stop_event.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            worker = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            worker.start()
            workers.append(worker)
        for worker in workers:
            worker.join(timeout=1.0)

    def _handle(self, conn):
        conn.settimeout(3.0)
        try:
            buf = b""
            while True:
                data = conn.recv(65536)
                if not data:
                    self.client_eof_seen.set()
                    return
                buf += data
                if buf.startswith(b"GET /json/version "):
                    if b"\r\n\r\n" in buf:
                        body = b'{"Browser":"Fake/1.0","webSocketDebuggerUrl":"ws://127.0.0.1:9222/devtools/browser/1"}'
                        resp = (
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: application/json\r\n"
                            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
                        )
                        conn.sendall(resp)
                        buf = b""
                elif buf.startswith(b"CLOSE_ME\n"):
                    conn.sendall(b"BYE\n")
                    return
                elif buf.startswith(b"WAIT_EOF\n"):
                    conn.sendall(b"READY\n")
                    buf = b""
                else:
                    conn.sendall(buf)
                    buf = b""
        except OSError:
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass


def main():
    backend_port = pick_free_port(BACKEND_HOST)
    relay_port = pick_free_port("0.0.0.0")
    while relay_port == backend_port:
        relay_port = pick_free_port("0.0.0.0")

    backend = MockBackend(backend_port)
    backend.start()
    # Run the unmodified cdp-relay.py script while redirecting only its fixed guest ports
    # (9222/9223) to ephemeral ports so rapid reruns never collide with TCP TIME_WAIT.
    launcher = (
        "import runpy, socket, sys\n"
        "backend_port = int(sys.argv[2])\n"
        "relay_port = int(sys.argv[3])\n"
        "_orig_bind = socket.socket.bind\n"
        "_orig_connect = socket.create_connection\n"
        "def _bind(self, address):\n"
        "    if isinstance(address, tuple) and len(address) == 2 and address[1] == 9223:\n"
        "        address = (address[0], relay_port)\n"
        "    return _orig_bind(self, address)\n"
        "def _connect(address, *args, **kwargs):\n"
        "    if isinstance(address, tuple) and len(address) == 2 and address[1] == 9222:\n"
        "        address = (address[0], backend_port)\n"
        "    return _orig_connect(address, *args, **kwargs)\n"
        "socket.socket.bind = _bind\n"
        "socket.create_connection = _connect\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n"
    )
    relay = subprocess.Popen(
        [sys.executable, "-c", launcher, str(RELAY_SCRIPT), str(backend_port), str(relay_port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        wait_for_relay(relay_port)

        # 1. Bidirectional HTTP-like request/response.
        with socket.create_connection((BACKEND_HOST, relay_port), timeout=3.0) as client:
            client.sendall(b"GET /json/version HTTP/1.1\r\nHost: 127.0.0.1:9223\r\n\r\n")
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = client.recv(4096)
                assert chunk, "unexpected EOF waiting for HTTP headers"
                raw += chunk
            headers, rest = raw.split(b"\r\n\r\n", 1)
            assert headers.startswith(b"HTTP/1.1 200 OK"), headers
            assert b"Fake/1.0" in rest or b"Fake/1.0" in client.recv(4096)

        # 2. Multi-frame small-packet bidirectional streaming (CDP-like JSON frames).
        with socket.create_connection((BACKEND_HOST, relay_port), timeout=3.0) as client:
            for idx in range(40):
                frame = ('{"id":%d,"method":"Runtime.evaluate","params":{"expr":"1+%d"}}\n' % (idx, idx)).encode("ascii")
                client.sendall(frame)
                echoed = recv_exact(client, len(frame))
                assert echoed == frame, "frame mismatch at %d: %r != %r" % (idx, echoed, frame)

        # 3. Multiple concurrent connections with distinct payloads (no cross-talk).
        def run_client(client_id):
            with socket.create_connection((BACKEND_HOST, relay_port), timeout=3.0) as client:
                for step in range(10):
                    payload = ("client-%d-step-%d-%s\n" % (client_id, step, "x" * (client_id + 5))).encode("ascii")
                    client.sendall(payload)
                    echoed = recv_exact(client, len(payload))
                    assert echoed == payload, "cross-talk for client %d: %r != %r" % (client_id, echoed, payload)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(run_client, cid) for cid in range(6)]
            for future in futures:
                future.result()

        # 4. Client-initiated EOF propagates cleanly to backend.
        backend.client_eof_seen.clear()
        client = socket.create_connection((BACKEND_HOST, relay_port), timeout=3.0)
        client.sendall(b"WAIT_EOF\n")
        assert recv_exact(client, len(b"READY\n")) == b"READY\n"
        client.close()
        assert backend.client_eof_seen.wait(timeout=2.0), "backend did not observe client EOF"

        # 5. Backend-initiated EOF propagates cleanly to client.
        with socket.create_connection((BACKEND_HOST, relay_port), timeout=3.0) as client:
            client.settimeout(2.0)
            client.sendall(b"CLOSE_ME\n")
            assert recv_exact(client, len(b"BYE\n")) == b"BYE\n"
            assert client.recv(4096) == b"", "expected clean EOF after backend closed"

        print("Validated cdp-relay.py HTTP forwarding, multi-frame streaming, concurrency, and bidirectional EOF.")
    finally:
        relay.terminate()
        try:
            relay.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            relay.kill()
            relay.wait(timeout=2.0)
        backend.stop()


if __name__ == "__main__":
    main()
