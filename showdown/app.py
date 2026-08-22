"""Flask entry: POST /move, GET /health."""

from flask import Flask, request, jsonify

import policy
from logging_util import log_move

app = Flask(__name__)


@app.post("/move")
def move():
    req = request.get_json(force=True, silent=True) or {}
    resp = policy.decide(req)
    diag = policy.diagnostics(req)
    log_move(req, resp, diag)
    return jsonify(resp)


@app.get("/health")
def health():
    return "ok", 200


if __name__ == "__main__":
    app.run(port=5000)
