"""A small notes service on the standard library."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NOTES: list[dict[str, str]] = []


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/notes":
            self._send(200, NOTES)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/notes":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0"))
        note = json.loads(self.rfile.read(length) or b"{}")
        if not note.get("text"):
            return self._send(400, {"error": "text is required"})
        NOTES.append({"text": str(note["text"])})
        self._send(201, NOTES[-1])

    def log_message(self, *args: object) -> None:
        pass


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    server = make_server(8000)
    print("listening on http://127.0.0.1:8000")
    server.serve_forever()
