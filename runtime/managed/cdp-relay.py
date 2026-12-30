import select
import socket
import socketserver

class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with socket.create_connection(("127.0.0.1", 9222)) as browser:
            browser.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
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
    allow_reuse_address = True


proxy = ThreadedRelay(("0.0.0.0", 9223), Relay)
proxy.serve_forever()
