"""Synthetic login and mutation service for the physical experiment."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import sqlite3
import select
import socket
import socketserver
from threading import Thread

db = sqlite3.connect("/data/probe.sqlite")
db.execute("CREATE TABLE IF NOT EXISTS state (value TEXT)")
if not db.execute("SELECT 1 FROM state").fetchone():
    db.execute("INSERT INTO state VALUES ('original')")
    db.commit()
memory = "original"


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, content, kind, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content.encode())

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, "Ready", "text/plain")
        elif self.path == "/login":
            self.reply(303, "", "text/plain", [("Set-Cookie", "login=synthetic; Path=/; HttpOnly"), ("Location", "/")])
        elif self.headers.get("Cookie") != "login=synthetic":
            self.reply(401, "Login required", "text/plain")
        elif self.path == "/state":
            disk = db.execute("SELECT value FROM state").fetchone()[0]
            self.reply(200, json.dumps({"memory":memory, "disk":disk, "pid":os.getpid()}), "application/json")
        else:
            self.reply(200, '''<!doctype html><title>Snapshot experiment</title>
<h1>Signed in</h1><button id="change">Change</button>
<script>
document.querySelector("#change").onclick = () =>
  fetch("/state", {method:"POST",body:window.nextValue}).then(() => document.querySelector("h1").textContent = window.nextValue);
</script>''', "text/html")

    def do_POST(self):
        global memory
        if self.path != "/state" or self.headers.get("Cookie") != "login=synthetic":
            self.reply(403, "Forbidden", "text/plain")
            return
        memory = self.rfile.read(int(self.headers["Content-Length"])).decode()
        db.execute("UPDATE state SET value = ?", (memory,))
        db.commit()
        self.reply(200, "Changed", "text/plain")


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.create_connection(("127.0.0.1", 9222)) as browser:
            streams = {browser: self.request, self.request: browser}
            while True:
                readable, _, _ = select.select(list(streams), [], [])
                for stream in readable:
                    data = stream.recv(65536)
                    if not data:
                        return
                    streams[stream].sendall(data)


class ThreadedRelay(socketserver.ThreadingTCPServer):
    daemon_threads = True


proxy = ThreadedRelay(("0.0.0.0", 9223), Relay)
Thread(target=proxy.serve_forever, daemon=True).start()
HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
