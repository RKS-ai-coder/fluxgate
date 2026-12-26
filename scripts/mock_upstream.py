import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

SERVICE_NAME = os.getenv("SERVICE_NAME", "mock-upstream")
PORT = int(os.getenv("PORT", "8001"))


class MockUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Upstream-Service", SERVICE_NAME)
        self.end_headers()

        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self) -> None:
        parsed = urlsplit(self.path)
        content_length = int(self.headers.get("Content-Length", "0"))
        request_body = self.rfile.read(content_length) if content_length > 0 else b""

        if parsed.path == "/health":
            self._send_json(200, {"status": "healthy", "service": SERVICE_NAME})
            return

        if parsed.path.startswith("/status/"):
            raw_code = parsed.path.removeprefix("/status/")
            try:
                status_code = int(raw_code)
            except ValueError:
                self._send_json(400, {"detail": "Invalid status code"})
                return

            if not (100 <= status_code <= 599):
                self._send_json(400, {"detail": "Status code out of range"})
                return

            self._send_json(
                status_code,
                {"service": SERVICE_NAME, "status": status_code},
            )
            return

        self._send_json(
            200,
            {
                "service": SERVICE_NAME,
                "method": self.command,
                "path": parsed.path,
                "query": parsed.query,
                "headers": {
                    key.lower(): value for key, value in self.headers.items()
                },
                "body": request_body.decode("utf-8", errors="replace"),
            },
        )

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def do_PATCH(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self._handle()

    def do_OPTIONS(self) -> None:
        self._handle()

    def log_message(self, format: str, *args) -> None:
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), MockUpstreamHandler)
    server.serve_forever()
