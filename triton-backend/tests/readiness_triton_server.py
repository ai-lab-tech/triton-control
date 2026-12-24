"""Synthetic Triton HTTP fixture used only inside qualification pods."""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MODE = sys.argv[1]


class Handler(BaseHTTPRequestHandler):
    attempts = 0

    def do_POST(self):
        if self.path != "/v2/repository/index":
            self.send_error(404)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'[{"name":"iris","version":"1","state":"READY"}]')

    def do_GET(self):
        ok = self.path in {"/v2/health/live", "/v2/health/ready", "/v2/models/iris/versions/1/ready"}
        if self.path == "/v2/models/iris/versions/2/ready":
            Handler.attempts += 1
            ok = MODE == "slow" and Handler.attempts > 2
        self.send_response(200 if ok else 503)
        self.end_headers()


if __name__ == "__main__":
    if MODE == "declared":
        repositories = [arg for arg in sys.argv if arg.startswith("--model-repository=")]
        if repositories != ["--model-repository=/models"]:
            raise ValueError(f"Unexpected repository arguments: {repositories}")
        config = json.loads(Path("/models/iris/1/model.json").read_bytes())
        weights = Path(config["model"])
        if (weights != Path("/models/iris/1/weights")
                or (weights / "model.bin").read_bytes() != b"synthetic model fixture"):
            raise ValueError("Missing local model weights")
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
