from __future__ import annotations

import argparse
import json
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

try:
    from .solver import solve_batch
except ImportError:  # pragma: no cover - supports direct `python server.py`
    from solver import solve_batch


ENDPOINT = "/kan-cheong-delivery-driver"


class KCDDRequestHandler(BaseHTTPRequestHandler):
    server_version = "KCDD/1.0"

    def do_POST(self):
        if urlparse(self.path).path != ENDPOINT:
            self._send_json({"error": "not found"}, status=404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_length).decode("utf-8")
            payload = json.loads(raw_body, parse_float=Fraction)
            result = solve_batch(payload)
        except Exception as exc:  # keep malformed requests debuggable
            self._send_json({"error": str(exc)}, status=400)
            return

        self._send_json(result)

    def log_message(self, format, *args):  # noqa: A002 - stdlib API name
        return

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the KCDD HTTP endpoint.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.host, args.port), KCDDRequestHandler)
    print(f"Serving {ENDPOINT} on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

