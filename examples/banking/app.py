"""Self-contained banking example server backed by SQLite."""
import argparse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import threading
from urllib.parse import parse_qs


def currency(cents):
    return f"${cents / 100:.2f}"


def make_handler(db_path):
    lock = threading.Lock()
    state = {"defect": False}

    def connect():
        conn = sqlite3.connect(db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db():
        conn = connect()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, balance INTEGER NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS transfers (sender TEXT, recipient TEXT, amount INTEGER, fee INTEGER)")
        finally:
            conn.close()

    init_db()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, body, content_type="application/json"):
            data = json.dumps(body).encode() if content_type == "application/json" else body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def balance(self, conn, user_id):
            row = conn.execute("SELECT balance FROM accounts WHERE id = ?", (user_id,)).fetchone()
            return row["balance"] if row is not None else None

        def current_user(self):
            header = self.headers.get("Cookie", "")
            cookie = SimpleCookie()
            cookie.load(header)
            user = cookie["user"].value if "user" in cookie else None
            return user if user in ("Alice", "Bob") else None

        def do_GET(self):
            if self.path == "/health":
                return self.reply(200, "Ready", "text/plain")
            account = re.match(r"^/accounts/(Alice|Bob)$", self.path)
            if account:
                with lock:
                    conn = connect()
                    try:
                        return self.reply(200, {"balance": self.balance(conn, account.group(1))})
                    finally:
                        conn.close()
            user = self.current_user()
            if self.path == "/session":
                return self.reply(200, {"user": user})
            if not user:
                return self.reply(401, {"error": "Sign in required"})
            self.render(user, message="")

        def do_POST(self):
            if self.path == "/defect":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode() if length else ""
                payload = json.loads(raw) if raw else {}
                with lock:
                    state["defect"] = bool(payload.get("enabled", True))
                return self.reply(200, {"defect": state["defect"]})
            user = self.current_user()
            if not user:
                return self.reply(401, {"error": "Sign in required"})
            if self.path != "/transfer":
                return self.reply(404, {"error": "Not found"})
            length = int(self.headers.get("Content-Length", "0"))
            form = parse_qs(self.rfile.read(length).decode())
            recipient = form.get("recipient", [""])[0]
            try:
                amount = int(form.get("amount", [""])[0])
            except ValueError:
                return self.reply(400, {"error": "Invalid transfer"})
            if recipient not in ("Alice", "Bob") or recipient == user or amount <= 0:
                return self.reply(400, {"error": "Invalid transfer"})
            with lock:
                fee = 100 if state["defect"] else 0
                conn = connect()
                try:
                    if (self.balance(conn, user) or 0) < amount + fee:
                        message = "Insufficient funds"
                    else:
                        conn.execute("BEGIN")
                        try:
                            conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ?", (amount + fee, user))
                            conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount, recipient))
                            conn.execute("INSERT INTO transfers VALUES (?,?,?,?)", (user, recipient, amount, fee))
                            conn.execute("COMMIT")
                        except Exception:
                            conn.execute("ROLLBACK")
                            raise
                        message = "Transfer complete"
                finally:
                    conn.close()
            self.render(user, message=message)

        def render(self, user, message):
            if self.path == "/transfer" and self.command == "GET":
                page = (
                    '<h1>Transfer</h1><form method="post">'
                    '<label for="recipient">Recipient</label>'
                    '<select id="recipient" name="recipient"><option>Alice</option><option>Bob</option></select>'
                    '<label>Amount <input name="amount" inputmode="numeric"></label>'
                    '<button>Send</button></form>'
                )
            else:
                with lock:
                    conn = connect()
                    try:
                        amount = self.balance(conn, user) or 0
                    finally:
                        conn.close()
                page = (
                    f'<h1>Account Summary</h1><p data-testid="name">{user}</p>'
                    f'<p data-testid="balance">{currency(amount)}</p>'
                    '<a href="/transfer">Transfer</a><p data-testid="activity">Recent activity loaded</p>'
                )
            status = f'<p role="status">{message}</p>' if message else ""
            html = (
                '<!doctype html><html lang="en"><meta charset="utf-8">'
                '<meta name="color-scheme" content="light dark">'
                f'<title>Banking</title><main>{page}{status}</main></html>'
            )
            self.reply(200, html, "text/html")

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.work_dir / "app.sqlite"))
    server.serve_forever()


if __name__ == "__main__":
    main()
