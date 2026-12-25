"""Optional guest-local filesystem and SQLite adapter for a trusted test VM."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--listen", default="10.0.2.15")
    parser.add_argument("--port", type=int, default=9230)
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir():
        parser.error("workspace must be a directory")
    GuestServer((args.listen, args.port), handler(workspace)).serve_forever()
