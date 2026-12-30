"""Zero-dependency host-side mock and cassette server for Pinball."""
from collections import defaultdict, deque
import base64
from datetime import datetime, timezone
import http.server
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

DEFAULT_REDACTED_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cf-aig-authorization",
    "x-api-key",
    "api-key",
    "cookie",
    "set-cookie",
})

HOP_BY_HOP_HEADERS = frozenset({
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "upgrade",
    "accept-encoding",
    "content-encoding",
})

ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}")


def _normalize_path(path):
    if not path:
        return "/"
    return path if path.startswith("/") else "/" + path


def _read_request_body(handler):
    transfer_encoding = handler.headers.get("Transfer-Encoding", "").lower()
    if "chunked" in transfer_encoding:
        chunks = []
        while True:
            line = handler.rfile.readline()
            if not line:
                break
            size_text = line.split(b";", 1)[0].strip()
            if not size_text:
                continue
            size = int(size_text, 16)
            if size == 0:
                while True:
                    trailer = handler.rfile.readline()
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            chunks.append(handler.rfile.read(size))
            handler.rfile.read(2)  # trailing CRLF
        return b"".join(chunks)
    length_header = handler.headers.get("Content-Length")
    if length_header is not None:
        length = int(length_header)
        if length > 0:
            return handler.rfile.read(length)
    return b""


def _headers_to_dict(headers):
    result = {}
    for key, value in headers.items():
        lower = key.lower()
        if lower in result:
            result[lower] = f"{result[lower]}, {value}"
        else:
            result[lower] = value
    return result


def _redact_headers(headers, extra_redacted):
    blocked = DEFAULT_REDACTED_HEADERS | {h.lower() for h in extra_redacted}
    return {
        k: ("[REDACTED]" if k.lower() in blocked else v)
        for k, v in headers.items()
    }


def _scrub_secrets(text, secrets):
    for secret in secrets:
        if len(secret) >= 4:
            text = text.replace(secret, "[REDACTED]")
    return text


def _encode_body(raw_bytes, content_type, secrets=()):
    if not raw_bytes:
        return {}
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return {"body_base64": base64.b64encode(raw_bytes).decode("ascii")}
    if secrets:
        text = _scrub_secrets(text, secrets)
    is_json = "json" in (content_type or "").lower()
    if is_json:
        try:
            return {"body_json": json.loads(text)}
        except ValueError:
            pass
    return {"body_text": text}


def _decode_body(payload):
    if "body_json" in payload:
        return json.dumps(payload["body_json"]).encode("utf-8"), True
    if "body_text" in payload:
        return str(payload["body_text"]).encode("utf-8"), False
    if "body_base64" in payload:
        return base64.b64decode(payload["body_base64"]), False
    if "body" in payload:
        body = payload["body"]
        if isinstance(body, (dict, list, bool, int, float)) or body is None:
            return json.dumps(body).encode("utf-8"), True
        return str(body).encode("utf-8"), False
    return b"", False


def _parse_json_maybe(raw_bytes, content_type):
    if not raw_bytes:
        return None, ""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None, ""
    if "json" in (content_type or "").lower() or text.lstrip().startswith(("{", "[")):
        try:
            return json.loads(text), text
        except ValueError:
            pass
    return None, text


class _QuietThreadingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class MockServer:
    def __init__(self, config):
        self.config = config
        self.dir = Path(config["dir"])
        self.services = config.get("services", {})
        self.default_mode = config.get("mode", "replay")
        self._lock = threading.Lock()
        self._reset_scope({
            "kind": "test",
            "scenario": "",
            "source": None,
            "cassette": "",
            "mode": self.default_mode,
        })

        owner = self

        class DataHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _send(self, status, headers, body):
                self.send_response(status)
                sent_ct = False
                for key, value in headers.items():
                    lower = key.lower()
                    if lower in ("content-length", "transfer-encoding", "connection", "keep-alive", "content-encoding"):
                        continue
                    if lower == "content-type":
                        sent_ct = True
                    self.send_header(key, value)
                if body and not sent_ct:
                    self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)

            def _dispatch(self):
                body = _read_request_body(self)
                headers = _headers_to_dict(self.headers)
                status, resp_headers, resp_body = owner._handle_data(
                    self.command, self.path, headers, body
                )
                self._send(status, resp_headers, resp_body)

            do_GET = _dispatch
            do_POST = _dispatch
            do_PUT = _dispatch
            do_PATCH = _dispatch
            do_DELETE = _dispatch
            do_HEAD = _dispatch
            do_OPTIONS = _dispatch

        class ControlHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _send_json(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self):
                raw = _read_request_body(self)
                return json.loads(raw.decode("utf-8")) if raw else {}

            def do_GET(self):
                if self.path == "/health":
                    self._send_json(200, {"ok": True})
                elif self.path == "/requests":
                    self._send_json(200, {"requests": owner.query_requests({})})
                else:
                    self._send_json(404, {"error": f"Unknown control route: {self.path}"})

            def do_POST(self):
                try:
                    payload = self._read_json()
                    if self.path == "/scope":
                        owner.set_scope(payload)
                        self._send_json(200, {"ok": True})
                    elif self.path == "/stub":
                        owner.add_stub(payload)
                        self._send_json(200, {"ok": True})
                    elif self.path == "/reset":
                        owner.reset_stubs(payload.get("service"))
                        self._send_json(200, {"ok": True})
                    elif self.path == "/query":
                        self._send_json(200, {"requests": owner.query_requests(payload)})
                    elif self.path == "/flush":
                        self._send_json(200, owner.flush())
                    else:
                        self._send_json(404, {"error": f"Unknown control route: {self.path}"})
                except Exception as error:
                    self._send_json(400, {"error": str(error)})

        self.data_server = _QuietThreadingServer(("127.0.0.1", 0), DataHandler)
        self.control_server = _QuietThreadingServer(("127.0.0.1", 0), ControlHandler)
        self.data_port = self.data_server.server_address[1]
        self.control_port = self.control_server.server_address[1]
        self._data_thread = threading.Thread(
            target=self.data_server.serve_forever,
            kwargs={"poll_interval": 0.005},
            daemon=True,
        )
        self._control_thread = threading.Thread(
            target=self.control_server.serve_forever,
            kwargs={"poll_interval": 0.005},
            daemon=True,
        )
        self._data_thread.start()
        self._control_thread.start()

    def close(self):
        for server in (self.data_server, self.control_server):
            try:
                server.shutdown()
            finally:
                server.server_close()

    def _reset_scope(self, scope):
        self.scope = {
            "kind": scope.get("kind", "test"),
            "scenario": scope.get("scenario", ""),
            "source": scope.get("source"),
            "cassette": scope.get("cassette", ""),
            "mode": scope.get("mode") or self.default_mode,
        }
        self.stubs = []
        self.requests = []
        self.misses = []
        self.recorded = []
        self.transport_errors = []
        self.cassette_queues = defaultdict(deque)
        if self.scope["mode"] == "replay" and self.scope["cassette"]:
            cassette_path = self.dir / self.scope["cassette"]
            if cassette_path.is_file():
                data = json.loads(cassette_path.read_text("utf-8"))
                for interaction in data.get("interactions", []):
                    key = (
                        interaction["service"],
                        interaction["method"].upper(),
                        _normalize_path(interaction["path"]),
                    )
                    self.cassette_queues[key].append(interaction)

    def set_scope(self, payload):
        with self._lock:
            self._reset_scope(payload)

    def add_stub(self, stub):
        with self._lock:
            self.stubs.append({
                "service": stub["service"],
                "path": _normalize_path(stub["path"]),
                "method": stub["method"].upper() if stub.get("method") else None,
                "status": int(stub.get("status", 200)),
                "headers": {str(k): str(v) for k, v in (stub.get("headers") or {}).items()},
                "body": stub.get("body"),
                "has_body": "body" in stub,
                "body_text": stub.get("body_text"),
                "once": bool(stub.get("once", True)),
                "delay_ms": int(stub.get("delay_ms", 0)),
            })

    def reset_stubs(self, service=None):
        with self._lock:
            if service:
                self.stubs = [s for s in self.stubs if s["service"] != service]
            else:
                self.stubs = []

    def query_requests(self, filt):
        service = filt.get("service")
        method = filt.get("method").upper() if filt.get("method") else None
        path = _normalize_path(filt["path"]) if filt.get("path") else None
        with self._lock:
            return [
                entry
                for entry in self.requests
                if (service is None or entry["service"] == service)
                and (method is None or entry["method"] == method)
                and (path is None or entry["path"] == path)
            ]

    def flush(self):
        with self._lock:
            mode = self.scope["mode"]
            cassette_rel = self.scope["cassette"]
            misses = list(self.misses)
            transport_errors = list(self.transport_errors)
            recorded_count = len(self.recorded)
            cassette_written = False
            if mode == "record" and cassette_rel and recorded_count > 0 and not transport_errors:
                target = self.dir / cassette_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                document = {
                    "version": 1,
                    "scenario": self.scope["scenario"],
                    "source": self.scope["source"],
                    "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "interactions": self.recorded,
                }
                tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(document, indent=2) + "\n", "utf-8")
                os.replace(tmp, target)
                cassette_written = True
            return {
                "misses": misses,
                "transport_errors": transport_errors,
                "recorded_count": recorded_count,
                "cassette_written": cassette_written,
                "cassette": cassette_rel,
            }

    def _split_service(self, raw_path):
        if "?" in raw_path:
            path_only, query = raw_path.split("?", 1)
        else:
            path_only, query = raw_path, ""
        stripped = path_only.lstrip("/")
        if not stripped:
            return None, "/", query
        if "/" in stripped:
            service, rest = stripped.split("/", 1)
            return service, "/" + rest, query
        return stripped, "/", query

    def _expand_upstream_headers(self, raw_headers):
        expanded = {}
        secrets = []
        for key, template in raw_headers.items():
            missing = []

            def replace(match):
                name = match.group(1)
                value = os.environ.get(name, "")
                if not value:
                    missing.append(name)
                    return ""
                secrets.append(value)
                return value

            value = ENV_VAR_PATTERN.sub(replace, template)
            if missing:
                raise RuntimeError(
                    f"Missing required host environment variable(s) for mock upstream header {key!r}: {', '.join(missing)}"
                )
            expanded[key] = value
        return expanded, secrets

    def _record_request_entry(self, service, method, sub_path, query, headers, raw_body, status, source):
        body_json, body_text = _parse_json_maybe(raw_body, headers.get("content-type", ""))
        self.requests.append({
            "service": service,
            "method": method,
            "path": sub_path,
            "query": query,
            "headers": headers,
            "body": body_text,
            "body_json": body_json,
            "status": status,
            "source": source,
        })

    def _json_error(self, status, message):
        return status, {"content-type": "application/json"}, json.dumps({"error": message}).encode("utf-8")

    def _handle_data(self, method, raw_path, headers, body):
        method = method.upper()
        service, sub_path, query = self._split_service(raw_path)
        if not service or service not in self.services:
            return self._json_error(404, f"Unknown mock service {service!r}")

        # 1. Programmatic stubs always take precedence.
        matched_stub = None
        with self._lock:
            for idx, stub in enumerate(self.stubs):
                if (
                    stub["service"] == service
                    and stub["path"] == sub_path
                    and (stub["method"] is None or stub["method"] == method)
                ):
                    matched_stub = stub
                    if stub["once"]:
                        self.stubs.pop(idx)
                    break
        if matched_stub is not None:
            if matched_stub["delay_ms"] > 0:
                time.sleep(matched_stub["delay_ms"] / 1000.0)
            payload = {}
            if matched_stub["has_body"]:
                payload["body"] = matched_stub["body"]
            elif matched_stub["body_text"] is not None:
                payload["body_text"] = matched_stub["body_text"]
            resp_body, is_json = _decode_body(payload)
            resp_headers = dict(matched_stub["headers"])
            if is_json and not any(k.lower() == "content-type" for k in resp_headers):
                resp_headers["content-type"] = "application/json"
            with self._lock:
                self._record_request_entry(service, method, sub_path, query, headers, body, matched_stub["status"], "stub")
            return matched_stub["status"], resp_headers, resp_body

        # 2. Replay mode serves from the active cassette.
        with self._lock:
            mode = self.scope["mode"]
            cassette_rel = self.scope["cassette"]
            if mode == "replay":
                key = (service, method, sub_path)
                queue = self.cassette_queues.get(key)
                if queue:
                    interaction = queue.popleft()
                    resp = interaction["response"]
                    resp_body, is_json = _decode_body(resp)
                    resp_headers = dict(resp.get("headers") or {})
                    if is_json and not any(k.lower() == "content-type" for k in resp_headers):
                        resp_headers["content-type"] = "application/json"
                    status = int(resp.get("status", 200))
                    self._record_request_entry(service, method, sub_path, query, headers, body, status, "cassette")
                    return status, resp_headers, resp_body
                message = (
                    f"PINBALL_MOCK_MISS: no cassette interaction for {service} {method} {sub_path}"
                    + (f" in {cassette_rel}" if cassette_rel else "")
                    + ". Re-run with --record."
                )
                self.misses.append({
                    "service": service,
                    "method": method,
                    "path": sub_path,
                    "query": query,
                    "cassette": cassette_rel,
                    "message": message,
                })
                self._record_request_entry(service, method, sub_path, query, headers, body, 599, "miss")
                return self._json_error(599, message)

        # 3. Record / Live mode forwards to the configured upstream on the host.
        service_cfg = self.services[service]
        upstream = service_cfg.get("upstream")
        if not upstream:
            message = f"Mock service {service!r} has no upstream URL configured for --{mode}"
            with self._lock:
                self.transport_errors.append(message)
                self._record_request_entry(service, method, sub_path, query, headers, body, 598, "error")
            return self._json_error(598, message)

        try:
            injected, secrets = self._expand_upstream_headers(service_cfg.get("upstream_headers") or {})
        except RuntimeError as error:
            message = str(error)
            with self._lock:
                self.transport_errors.append(message)
                self._record_request_entry(service, method, sub_path, query, headers, body, 598, "error")
            return self._json_error(598, message)

        target_url = upstream.rstrip("/") + sub_path + (f"?{query}" if query else "")
        out_headers = {}
        for key, value in headers.items():
            if key.lower() not in HOP_BY_HOP_HEADERS:
                out_headers[key] = value
        # Case-insensitive override with host-injected headers.
        for key, value in injected.items():
            for existing in [k for k in out_headers if k.lower() == key.lower()]:
                del out_headers[existing]
            out_headers[key] = value

        req = urllib.request.Request(
            target_url,
            data=body if method not in ("GET", "HEAD") and body else None,
            headers=out_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                status = response.status
                raw_resp_headers = _headers_to_dict(response.headers)
                resp_body = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            raw_resp_headers = _headers_to_dict(error.headers) if error.headers else {}
            resp_body = error.read() if error.fp is not None else b""
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            message = f"Mock upstream error for {service} {method} {sub_path}: {error}"
            with self._lock:
                self.transport_errors.append(message)
                self._record_request_entry(service, method, sub_path, query, headers, body, 598, "error")
            return self._json_error(598, message)

        clean_resp_headers = {
            k: v for k, v in raw_resp_headers.items() if k.lower() not in HOP_BY_HOP_HEADERS
        }
        with self._lock:
            self._record_request_entry(service, method, sub_path, query, headers, body, status, mode)
            if mode == "record":
                extra = service_cfg.get("redact_headers") or []
                rec_req_headers = {
                    k: _scrub_secrets(v, secrets)
                    for k, v in _redact_headers(headers, extra).items()
                    if k.lower() not in ("host", "content-length", "connection")
                }
                rec_resp_headers = {
                    k: _scrub_secrets(v, secrets)
                    for k, v in _redact_headers(clean_resp_headers, extra).items()
                }
                interaction = {
                    "service": service,
                    "method": method,
                    "path": sub_path,
                    "query": query,
                    "request": {
                        "headers": rec_req_headers,
                        **_encode_body(body, headers.get("content-type", ""), secrets),
                    },
                    "response": {
                        "status": status,
                        "headers": rec_resp_headers,
                        **_encode_body(resp_body, clean_resp_headers.get("content-type", ""), secrets),
                    },
                }
                self.recorded.append(interaction)
        return status, clean_resp_headers, resp_body


def _tcp_bridge(host, port):
    sock = socket.create_connection((host, int(port)))
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass

    def copy_in():
        try:
            stdin = sys.stdin.buffer
            while True:
                chunk = stdin.read1(65536) if hasattr(stdin, "read1") else stdin.read(65536)
                if not chunk:
                    break
                sock.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    thread = threading.Thread(target=copy_in, daemon=True)
    thread.start()
    try:
        stdout = sys.stdout.buffer
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            stdout.write(chunk)
            stdout.flush()
    except OSError:
        pass
    finally:
        sock.close()
        thread.join(timeout=2)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--bridge":
        _tcp_bridge(sys.argv[2], sys.argv[3])
    else:
        sys.exit("Usage: mock_server.py --bridge HOST PORT")
