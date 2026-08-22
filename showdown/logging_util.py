"""Append one JSONL line per /move: request + response + computed diagnostics."""

import json
import os
import threading

LOG_DIR = os.path.join(os.path.dirname(__file__), "logs")
_lock = threading.Lock()  # ponytail: single-process, but /move could overlap on threaded server


def log_move(req: dict, resp: dict, diag: dict) -> None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        match_id = req.get("match_id", "unknown")
        line = json.dumps({"req": req, "resp": resp, "diag": diag}, default=str)
        path = os.path.join(LOG_DIR, f"{match_id}.jsonl")
        with _lock, open(path, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass  # logging must never break a move
