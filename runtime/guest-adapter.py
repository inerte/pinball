"""Optional guest-local filesystem and SQLite adapter for a trusted test VM."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import hmac
import os
import re
import subprocess
import sys
import tempfile
import time
import json
from pathlib import Path
import sqlite3
import socketserver


def workspace_path(root, name):
    candidate = (root / name).resolve()
    candidate.relative_to(root)
    return candidate


def query(path, operation):
    read_only = operation["op"] == "sqlite.read"
    mode = "ro" if read_only else "rwc"
    connection = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=2)
    with closing(connection) as db, db:
        def authorize(action, _first, second, _database, _trigger):
            if read_only:
                functions = {"count", "sum", "min", "max", "avg", "coalesce", "lower", "upper", "length"}
                if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT):
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_FUNCTION and second in functions:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION and second == "load_extension":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(authorize)
        db.row_factory = sqlite3.Row
        cursor = db.execute(operation["sql"], operation.get("args", []))
        if not read_only:
            return None
        rows = cursor.fetchall()
        if operation.get("result") == "rows":
            return [dict(row) for row in rows]
        if len(rows) != 1 or len(rows[0]) != 1:
            raise ValueError("Expected one SQLite scalar")
        return rows[0][0]


def dispatch(root, operation):
    opcode = operation["op"]
    source = workspace_path(root, operation.get("path", "app.sqlite"))
    if opcode == "fs.exists":
        return source.exists()
    if opcode == "fs.text":
        with source.open("rb") as stream:
            return stream.read(1024 * 1024 + 1).decode(errors="replace")
    if opcode == "fs.size":
        return source.stat().st_size
    if opcode == "fs.modified":
        return source.stat().st_mtime * 1000
    if opcode in ("sqlite.exec", "sqlite.read"):
        return query(source, operation)
    raise ValueError("Unsupported guest adapter operation")


class GuestServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer normally resolves the hostname here. Guests have no DNS egress.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def handler(workspace):
    class GuestAdapter(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(204 if self.path == "/health" else 404)
            self.end_headers()

        def do_POST(self):
            if self.path != "/operation":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 65536:
                    raise ValueError("Invalid operation size")
                operation = json.loads(self.rfile.read(length))
                result = json.dumps({"value": dispatch(workspace, operation)}, allow_nan=False).encode()
                if len(result) > 1024 * 1024:
                    raise ValueError("Guest adapter response is too large")
                status = 200
            except (OSError, KeyError, ValueError, TypeError, sqlite3.Error):
                status = 422
                result = b'{"error":"Guest adapter operation failed"}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        def log_message(self, *_):
            pass

    return GuestAdapter


HELPERS = Path("/pinball/helpers")
HELPER_HOME = "/var/lib/pinball/helpers"
CGROUPS = Path("/sys/fs/cgroup/pinball-helpers")


def run_helper(path, timeout):
    group = Path(tempfile.mkdtemp(dir=CGROUPS))
    process = None
    try:
        process = subprocess.Popen(
            [sys.executable, __file__, "--launch-helper", str(group), str(path)],
            cwd=HELPER_HOME, env={"HOME": HELPER_HOME, "PATH": "/usr/local/bin:/usr/bin:/bin"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            status = process.wait(timeout=timeout / 1000)
            return {"status": "exit", "code": status}
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            return {"status": "timeout"}
    finally:
        (group / "cgroup.kill").write_text("1")
        deadline = time.monotonic() + 2
        while "populated 0" not in (group / "cgroup.events").read_text().splitlines():
            if time.monotonic() >= deadline:
                raise RuntimeError("Helper cleanup could not be confirmed")
            time.sleep(0.01)
        group.rmdir()


def helper_handler(token):
    class Helpers(handler(None)):
        def do_POST(self):
            if self.path != "/run":
                self.send_error(404)
                return
            authorization = self.headers.get("Authorization", "").encode("latin-1")
            if not hmac.compare_digest(authorization, b"Bearer " + token):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 512:
                    raise ValueError()
                self.connection.settimeout(3)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or data.keys() != {"name", "timeout"}:
                    raise ValueError()
                name, timeout = data["name"], data["timeout"]
                if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
                    raise ValueError()
                if type(timeout) is not int or not 1 <= timeout <= 120000:
                    raise ValueError()
                path = HELPERS / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError()
            except (ValueError, OSError):
                self.send_error(400)
                return
            try:
                result = run_helper(path, timeout)
            except (OSError, RuntimeError):
                result = {"status": "unconfirmed"}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass
    return Helpers


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--launch-helper":
        group, executable = sys.argv[2:]
        (Path(group) / "cgroup.procs").write_text(str(os.getpid()))
        os.umask(0o077)
        os.execv("/usr/bin/setpriv", [
            "setpriv", "--reuid=65533", "--regid=65533", "--clear-groups",
            "--no-new-privs", "--bounding-set=-all", executable,
        ])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--listen", default="10.0.2.15")
    parser.add_argument("--port", type=int, default=9230)
    parser.add_argument("--helpers", action="store_true")
    args = parser.parse_args()
    if args.helpers:
        GuestServer((args.listen, args.port), helper_handler(Path("/pinball/helper-token").read_bytes())).serve_forever()
        sys.exit(0)
    if args.workspace is None:
        parser.error("--workspace is required")
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir():
        parser.error("workspace must be a directory")
    GuestServer((args.listen, args.port), handler(workspace)).serve_forever()
