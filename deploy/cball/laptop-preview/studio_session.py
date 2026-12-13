"""Verify private CBALL Site tickets on loopback for the temporary laptop ingress."""
import hashlib
import hmac
import re
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

KEY = bytes.fromhex(Path("/run/cball/studio-ticket.key").read_text().strip())
TICKET = re.compile(r"Bearer (v1\.[0-9]{10}\.[a-f0-9]{32})\.([0-9a-f]{64})")
AUDIENCE = b"cball-studio-91627b0:"

class Authorize(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        match = TICKET.fullmatch(self.headers.get("Authorization", ""))
        valid = False
        if self.path == "/verify" and match:
            data, signature = match.groups()
            expires = int(data.split(".")[1])
            remaining = expires - time.time()
            expected = hmac.new(KEY, AUDIENCE + data.encode("ascii"), hashlib.sha256).hexdigest()
            valid = 0 < remaining <= 330 and hmac.compare_digest(signature, expected)
        self.send_response(204 if valid else 401)
        if valid:
            bearer = Path("/run/cball/user.key").read_text().strip()
            self.send_header("X-Cball-Upstream", "Bearer " + bearer)
        self.send_header("Content-Length", "0")
        self.end_headers()

HTTPServer(("127.0.0.1", 18764), Authorize).serve_forever()
