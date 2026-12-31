import importlib.util
from pathlib import Path
import sqlite3
import tempfile

source = Path(__file__).resolve().parents[2] / "runtime/guest-adapter.py"
spec = importlib.util.spec_from_file_location("guest_adapter", source)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)

with tempfile.TemporaryDirectory() as directory:
    root = Path(directory).resolve()
    assert not adapter.dispatch(root, {"op": "fs.exists", "path": "readme"})
    (root / "readme").write_text("example")
    assert adapter.dispatch(root, {"op": "fs.text", "path": "readme"}) == "example"
    adapter.dispatch(root, {"op": "sqlite.exec", "sql": "CREATE TABLE entries (value INTEGER)"})
    adapter.dispatch(root, {"op": "sqlite.exec", "sql": "INSERT INTO entries VALUES (?)", "args": [3]})
    assert adapter.dispatch(root, {"op": "sqlite.read", "sql": "SELECT sum(value) FROM entries"}) == 3
    for operation in (
        {"op": "fs.text", "path": "../outside"},
        {"op": "sqlite.read", "sql": "DELETE FROM entries"},
        {"op": "sqlite.exec", "sql": "ATTACH DATABASE 'untrusted.db' AS external"},
    ):
        try:
            adapter.dispatch(root, operation)
        except (ValueError, sqlite3.Error):
            pass
        else:
            raise AssertionError(operation)

# Only authenticated, registered, well-shaped requests can reach the runner.
import http.client
import json
import threading
from unittest.mock import patch

with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    (root / "sample").touch()
    (root / "escape").symlink_to("/bin/sh")
    token = b"synthetic-test-token"
    with patch.object(adapter, "HELPERS", root), patch.object(
        adapter, "run_helper", return_value={"status": "exit", "code": 7},
    ) as runner, adapter.GuestServer(("127.0.0.1", 0), adapter.helper_handler(token)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()

        def post(name, authorization="", **extra):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            try:
                body = json.dumps(dict(name=name, timeout=1000, **extra))
                connection.request("POST", "/run", body, {"Authorization": authorization})
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        try:
            auth = "Bearer " + token.decode()
            assert post("sample")[0] == 403
            assert post("escape", auth)[0] == 400
            assert post("../sample", auth)[0] == 400
            assert post("sample", auth, args=["extra"])[0] == 400
            assert post("sample", auth) == (200, b'{"status": "exit", "code": 7}')
            runner.assert_called_once_with(root / "sample", 1000)
        finally:
            server.shutdown()
            thread.join()
