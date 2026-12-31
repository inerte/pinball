from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
import json
import uuid

database = Path(__file__).resolve().parent / "data" / "pickups.json"
mutations = Lock()


def save(pickups):
    pending = database.with_suffix(".tmp")
    pending.write_text(json.dumps(pickups))
    pending.replace(database)


if not database.exists():
    save({})


def create_pickup(pickups):
    key = uuid.uuid4().hex
    pickups[key] = "ready"
    save(pickups)
    return key


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path == "/":
            pickups = json.loads(database.read_text())
            states = ", ".join(pickups.values()) or "No pickups"
            page = f"""<!doctype html><title>Pickup board</title>
            <h1>Pickup board</h1><p data-testid="pickups">{states}</p>
            <form method="post" action="/new"><button>Create pickup</button></form>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode())
        elif self.path == "/health":
            self.respond(200, {})
        elif self.path == "/pickups":
            self.respond(200, list(json.loads(database.read_text()).values()))
        else:
            self.respond(404, {})

    def do_POST(self):
        with mutations:
            self.mutate_pickups()

    def mutate_pickups(self):
        pickups = json.loads(database.read_text())
        if self.path == "/new":
            create_pickup(pickups)
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()
            return
        if self.path == "/pickups":
            key = create_pickup(pickups)
            self.respond(201, {"id": key})
            return
        parts = self.path.split("/")
        if (len(parts) == 4 and parts[1] == "pickups"
                and pickups.get(parts[2]) == "ready" and parts[3] in ("complete", "cancel")):
            pickups[parts[2]] = {"complete": "completed", "cancel": "cancelled"}[parts[3]]
            save(pickups)
            self.respond(200, {})
        else:
            self.respond(409, {})


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
