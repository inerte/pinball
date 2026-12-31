from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import uuid

pickups = {}


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {})
        elif self.path == "/pickups":
            self.respond(200, list(pickups.values()))
        else:
            self.respond(404, {})

    def do_POST(self):
        if self.path == "/pickups":
            key = uuid.uuid4().hex
            pickups[key] = "ready"
            self.respond(201, {"id": key})
            return
        parts = self.path.split("/")
        if (len(parts) == 4 and parts[1] == "pickups"
                and pickups.get(parts[2]) == "ready" and parts[3] in ("complete", "cancel")):
            pickups[parts[2]] = {"complete": "completed", "cancel": "cancelled"}[parts[3]]
            self.respond(200, {})
        else:
            self.respond(409, {})


HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
