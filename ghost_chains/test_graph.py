"""Ghost Chains Phase 1 tests: example ladder, window boundary, properties."""
import copy

import pytest

import app as appmod
from graph import GhostGraph

BASE = "2026-06-08T12:{m:02d}:00Z"


def tx(i, u, v, minute=0, created=None, **extra):
    t = {"txId": f"tx_{i}", "fromUserId": u, "toUserId": v, "amount": 100.0,
         "createdAt": created or BASE.format(m=minute)}
    t.update(extra)
    return t


def run(stream):
    g = GhostGraph()
    return [g.process(t) for t in stream]


# ---- the five-example ladder ------------------------------------------------
EX1 = [tx(1, "M", "A", 0)]
EX2 = [tx(1, "M", "A", 0), tx(2, "A", "C", 1)]
EX3 = [tx(1, "M", "A", 0), tx(2, "M", "H", 1),
       tx(3, "A", "S", 2), tx(4, "H", "S", 3)]
EX4 = [tx(1, "M", "A", 0), tx(2, "A", "C", 1),
       tx(3, "C", "O", 2), tx(4, "O", "A", 3)]
EX5 = [tx(1, "M", "A", 0), tx(2, "A", "C", 1), tx(3, "C", "M", 2),
       tx(4, "A", "N", 3), tx(5, "N", "M", 4)]


def test_example_ladder():
    s1, s2, s3, s4, s5 = (run(ex)[-1] for ex in (EX1, EX2, EX3, EX4, EX5))
    assert s1 < s2 < s3 < s4 < s5
    assert s4 - s2 >= 0.3   # "meaningfully higher"
    assert s5 - s4 >= 0.1   # multi-loop meaningfully above single return


def test_all_scores_in_range():
    for ex in (EX1, EX2, EX3, EX4, EX5):
        for s in run(ex):
            assert 0.0 <= s <= 1.0


# ---- temporal: inclusive 24h boundary ("within the most recent 24 hours") --
def test_window_boundary_inclusive():
    # M->A at 12:00; A->M arriving exactly 24h later still sees it (age <= 24h).
    g = GhostGraph()
    g.process(tx(1, "M", "A", created="2026-06-08T12:00:00Z"))
    s = g.process(tx(2, "A", "M", created="2026-06-09T12:00:00Z"))
    assert s >= 0.70  # return tier: boundary edge is still active

    # 1 second past 24h: expired.
    g = GhostGraph()
    g.process(tx(1, "M", "A", created="2026-06-08T12:00:00Z"))
    s = g.process(tx(2, "A", "M", created="2026-06-09T12:00:01Z"))
    assert s == 0.0  # active view is empty: isolated, not a return


def test_fresh_cycle_outranks_stale_cycle():
    # Same structure; cycle evidence minutes old vs ~20h old.
    fresh = GhostGraph()
    fresh.process(tx(1, "M", "A", created="2026-06-09T11:00:00Z"))
    s_fresh = fresh.process(tx(2, "A", "M", created="2026-06-09T11:05:00Z"))
    stale = GhostGraph()
    stale.process(tx(1, "M", "A", created="2026-06-08T15:00:00Z"))
    s_stale = stale.process(tx(2, "A", "M", created="2026-06-09T11:05:00Z"))
    assert s_fresh > s_stale >= 0.70  # both cycles, fresh ranks higher


def test_expired_never_influences_scoring():
    # Old cycle evidence expires; only fresh edge remains -> extension, not return.
    g = GhostGraph()
    g.process(tx(1, "M", "A", created="2026-06-08T12:00:00Z"))
    g.process(tx(2, "A", "C", created="2026-06-09T11:00:00Z"))
    s = g.process(tx(3, "C", "M", created="2026-06-09T13:00:00Z"))  # tx1 expired
    # C reaches M? A->C fresh, M->A gone. M is a fresh node again -> extension.
    assert s < 0.45


# ---- idempotency ------------------------------------------------------------
def test_idempotent_resubmission():
    g = GhostGraph()
    scores = [g.process(t) for t in EX4]
    again = g.process(copy.deepcopy(EX4[1]))          # identical payload
    assert again == scores[1]
    conflict = dict(EX4[1], amount=9999.0)             # conflicting payload
    assert g.process(conflict) == scores[1]
    # State unchanged: next tx scores same as an uninterrupted control run.
    control = GhostGraph()
    for t in EX4:
        control.process(t)
    probe = tx(9, "A", "Z", 5)
    assert g.process(dict(probe)) == control.process(dict(probe))


# ---- determinism ------------------------------------------------------------
def test_reset_determinism():
    assert run(EX5) == run(EX5)


def test_self_loop_and_repeat():
    g = GhostGraph()
    assert g.process(tx(1, "M", "M", 0)) == 0.10
    g2 = GhostGraph()
    g2.process(tx(1, "M", "A", 0))
    r1 = g2.process(tx(2, "M", "A", 1))   # repeat: tiny bump, not no-op
    assert 0.15 < r1 < 0.42  # stays below the convergence band


def test_fan_out_bushier_than_chain():
    # M fans out to A,B,C then adds D: bushier tree than a straight chain.
    fan = GhostGraph()
    for i, dest in enumerate("ABC"):
        fan.process(tx(i, "M", dest, i))
    s_fan = fan.process(tx(9, "M", "D", 4))
    chain = GhostGraph()
    for i, (a, b) in enumerate([("M", "A"), ("A", "B"), ("B", "C")]):
        chain.process(tx(i, a, b, i))
    s_chain = chain.process(tx(9, "C", "D", 4))
    assert s_fan > s_chain == 0.15


# ---- HTTP layer -------------------------------------------------------------
@pytest.fixture()
def client():
    appmod.G = GhostGraph()
    return appmod.app.test_client()


def test_endpoints(client):
    assert client.get("/ghost-chains/health").get_json() == {"status": "ok"}
    r = client.post("/ghost-chains/reset", json={"clearTransactions": True})
    assert r.get_json() == {"clearTransactions": True}

    r = client.post("/ghost-chains/transactions", json={"transactions": EX2})
    body = r.get_json()
    assert [t["txId"] for t in body["transactions"]] == ["tx_1", "tx_2"]
    assert all(0.0 <= t["riskScore"] <= 1.0 for t in body["transactions"])


def test_batch_split_equals_one_batch(client):
    one = client.post("/ghost-chains/transactions",
                      json={"transactions": EX5}).get_json()["transactions"]
    client.post("/ghost-chains/reset", json={"clearTransactions": True})
    split = []
    for t in EX5:
        split += client.post("/ghost-chains/transactions",
                             json={"transactions": [t]}).get_json()["transactions"]
    assert one == split


def test_robustness(client):
    txs = [
        tx(1, "M", "A", 0, ipAddress="1.2.3.4", deviceId="dev9",
           futureField={"x": 1}),                       # unknown field
        tx(2, "A", "C", 1),                              # missing optionals
        {"txId": "tx_bad", "fromUserId": "X"},           # malformed
        tx(3, "C", "M", 2),                              # still processed
    ]
    r = client.post("/ghost-chains/transactions", json={"transactions": txs})
    assert r.status_code == 200
    body = r.get_json()["transactions"]
    assert len(body) == 4
    assert body[2] == {"txId": "tx_bad", "riskScore": 0.0}
    assert body[3]["riskScore"] >= 0.70  # cycle still detected around the junk
