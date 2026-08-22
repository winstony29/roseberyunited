"""Ghost Chains service. See SPEC.md."""
import threading

from flask import Flask, jsonify, request

from graph import GhostGraph

app = Flask(__name__)
G = GhostGraph()
LOCK = threading.Lock()  # ponytail: global lock; fine at 1 worker


@app.get("/ghost-chains/health")
def health():
    return jsonify(status="ok")


@app.post("/ghost-chains/reset")
def reset():
    global G
    body = request.get_json(silent=True, force=True) or {}
    with LOCK:
        G = GhostGraph()
    return jsonify(clearTransactions=bool(body.get("clearTransactions", True)))


@app.post("/ghost-chains/transactions")
def transactions():
    body = request.get_json(silent=True, force=True) or {}
    txs = body.get("transactions")
    if not isinstance(txs, list):
        txs = []
    out = []
    with LOCK:
        for tx in txs:
            if not isinstance(tx, dict):
                out.append({"txId": None, "riskScore": 0.0})
                continue
            out.append({"txId": tx.get("txId"), "riskScore": G.process(tx)})
    return jsonify(transactions=out)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
