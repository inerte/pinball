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
