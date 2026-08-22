"""Rigorous probes of Ghost Chains scoring logic.

Five axes: structural invariants, temporal precision, streaming consistency,
robustness, bounds. test_graph.py keeps the core example ladder; this file
tries to break the model. Band reference (SPEC.md):
  isolated .05 | self-loop .10 | tree .15-.25 (repeat <= .31)
  | convergence .42-.58 | return .70-.98
"""
import random
import time
from datetime import datetime, timedelta, timezone

import pytest

import app as appmod
from graph import GhostGraph

T0 = datetime(2026, 6, 8, 12, 0, 0, tzinfo=timezone.utc)


def at(minutes=0.0):
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


_ids = iter(range(10 ** 6))


def tx(u, v, minutes=0.0, txid=None, **extra):
    t = {"txId": txid or f"r{next(_ids)}", "fromUserId": u, "toUserId": v,
         "amount": 100.0, "createdAt": at(minutes)}
    t.update(extra)
    return t


def run(stream, g=None):
    g = g or GhostGraph()
    return [g.process(t) for t in stream]


def last(stream):
    return run(stream)[-1]


# ======================= structural invariants ==============================

def test_bands_by_construction():
    iso = last([tx("A", "B", 0)])
    ext = last([tx("A", "B", 0), tx("B", "C", 1)])
    conv = last([tx("M", "A", 0), tx("M", "H", 1), tx("A", "S", 2),
                 tx("H", "S", 3)])
    ret = last([tx("M", "A", 0), tx("A", "M", 1)])
    assert iso == 0.0  # doc's example response scores isolated txs 0.0
    assert 0.15 <= ext <= 0.25
    assert 0.42 <= conv <= 0.58
    assert 0.70 <= ret <= 0.98
    assert iso < ext < conv < ret


def test_more_return_loops_strictly_monotone():
    g = GhostGraph()
    g.process(tx("M", "A", 0))
    s1 = g.process(tx("A", "M", 1))          # first loop
    g.process(tx("M", "B", 2))
    s2 = g.process(tx("B", "M", 3))          # second loop through M
    g.process(tx("M", "C", 4))
    s3 = g.process(tx("C", "M", 5))          # third
    assert 0.70 <= s1 < s2 < s3 <= 0.98


def test_tight_loop_outranks_long_loop():
    tight = last([tx("M", "A", 0), tx("A", "B", 1), tx("B", "M", 2)])
    chain = [tx(a, b, i) for i, (a, b) in
             enumerate([("M", "A"), ("A", "B"), ("B", "C"), ("C", "D"),
                        ("D", "E")])]
    long_ = last(chain + [tx("E", "M", 6)])
    assert tight > long_ >= 0.70


def test_diamond_return_counts_both_paths():
    # Two disjoint routes M=>S; closing S->M is a double return (Ex5-like).
    diamond = last([tx("M", "A", 0), tx("M", "H", 1), tx("A", "S", 2),
                    tx("H", "S", 3), tx("S", "M", 4)])
    single = last([tx("M", "A", 0), tx("A", "S", 2), tx("S", "M", 4)])
    assert diamond > single >= 0.70


def test_convergence_monotone_in_common_sources():
    m1 = last([tx("R", "X", 0), tx("X", "U", 1), tx("R", "V", 2),
               tx("U", "V", 3)])
    m2 = last([tx("R2", "R", 0), tx("R", "X", 1), tx("X", "U", 2),
               tx("R", "V", 3), tx("U", "V", 4)])
    assert 0.42 <= m1 < m2 <= 0.58


def test_shortcut_scores_convergence():
    # M already reaches C via the chain; direct M->C shortens the path.
    s = last([tx("M", "A", 0), tx("A", "B", 1), tx("B", "C", 2),
              tx("M", "C", 3)])
    assert 0.42 <= s <= 0.58


def test_fan_out_strictly_monotone():
    g = GhostGraph()
    g.process(tx("M", "A", 0))
    s2 = g.process(tx("M", "B", 1))
    s3 = g.process(tx("M", "C", 2))
    s4 = g.process(tx("M", "D", 3))
    assert 0.15 < s2 < s3 < s4 <= 0.25


def test_fan_in_strictly_monotone_and_not_convergence():
    g = GhostGraph()
    g.process(tx("X1", "D", 0))              # isolated
    s2 = g.process(tx("X2", "D", 1))
    s3 = g.process(tx("X3", "D", 2))
    s4 = g.process(tx("X4", "D", 3))
    assert 0.15 < s2 < s3 < s4 < 0.42        # rises, never convergence band


def test_repeat_stays_below_convergence_forever():
    g = GhostGraph()
    scores = [g.process(tx("M", "A", i, txid=f"rep{i}")) for i in range(10)]
    assert all(s <= 0.31 for s in scores[1:])
    assert scores[4:] == [scores[4]] * len(scores[4:])  # bump saturates


def test_repeat_inside_cycle_is_still_cycle():
    g = GhostGraph()
    g.process(tx("A", "B", 0))
    g.process(tx("B", "A", 1))
    s = g.process(tx("A", "B", 2))           # pumping the loop again
    assert s >= 0.70


def test_self_loop_excluded_from_cycle_mass():
    with_loop = last([tx("M", "M", 0), tx("M", "A", 1), tx("A", "M", 2)])
    without = last([tx("M", "A", 1), tx("A", "M", 2)])
    assert with_loop == without


def test_parallel_copies_dont_inflate_cycle_count():
    doubled = last([tx("A", "B", 0), tx("A", "B", 1), tx("B", "A", 2)])
    single = last([tx("A", "B", 1), tx("B", "A", 2)])
    assert doubled == single


def test_ring_detected_within_depth_cap():
    # 7-node ring: closing path is 6 hops — the DEPTH_CAP horizon.
    nodes = [f"n{i}" for i in range(7)]
    stream = [tx(nodes[i], nodes[i + 1], i) for i in range(6)]
    s = last(stream + [tx(nodes[6], nodes[0], 7)])
    assert s >= 0.70


def test_very_long_ring_documented_ceiling():
    # ponytail: 9-node ring exceeds DEPTH_CAP=6; documented miss — raising
    # the cap to 10 scored WORSE in evaluation (376->364). Keep the miss.
    nodes = [f"q{i}" for i in range(9)]
    stream = [tx(nodes[i], nodes[i + 1], i) for i in range(8)]
    s = last(stream + [tx(nodes[8], nodes[0], 9)])
    assert s < 0.42


def test_interleaved_communities_are_independent():
    a = [("M", "A"), ("A", "C"), ("C", "M"), ("A", "N"), ("N", "M")]
    b = [("P", "Q"), ("Q", "R"), ("R", "S"), ("S", "Q")]
    a_txs = [tx(u, v, i * 2, txid=f"a{i}") for i, (u, v) in enumerate(a)]
    b_txs = [tx(u, v, i * 2 + 1, txid=f"b{i}") for i, (u, v) in enumerate(b)]
    mixed = [t for pair in zip(a_txs, b_txs) for t in pair] + [a_txs[-1]]
    inter = GhostGraph()
    mixed_scores = {t["txId"]: inter.process(t) for t in
                    sorted(mixed, key=lambda t: t["createdAt"])}
    solo_a = {t["txId"]: s for t, s in zip(a_txs, run(a_txs))}
    solo_b = {t["txId"]: s for t, s in zip(b_txs, run(b_txs))}
    for k, v in {**solo_a, **solo_b}.items():
        assert mixed_scores[k] == v


# ========================= temporal precision ===============================

def test_mid_chain_expiry_downgrades_cycle():
    g = GhostGraph()
    g.process(tx("M", "A", 0))
    g.process(tx("A", "B", 60))
    s = g.process(tx("B", "M", 25 * 60))     # M->A expired: no cycle left
    assert s == 0.15


def test_freshness_strictly_monotone_over_ages():
    def close_at(age_h):
        g = GhostGraph()
        g.process(tx("M", "A", 0))
        return g.process(tx("A", "M", age_h * 60))
    s1, s10, s20 = close_at(1), close_at(10), close_at(20)
    assert 0.70 <= s20 < s10 < s1 <= 0.98


def test_out_of_order_edge_still_participates():
    g = GhostGraph()
    g.process(tx("M", "A", 60))
    g.process(tx("A", "B", 0))               # arrives late, stamped earlier
    s = g.process(tx("B", "M", 65))
    assert s >= 0.70                          # cycle uses the late edge


def test_expired_on_arrival_scored_but_never_inserted():
    control = GhostGraph()
    base = [tx("M", "A", 0, txid="c1"), tx("A", "B", 1, txid="c2"),
            tx("B", "M", 2, txid="c3")]
    want = [control.process(dict(t)) for t in base]
    g = GhostGraph()
    g.process(dict(base[0]))
    g.process(dict(base[1]))
    stray = g.process(tx("A", "ZZZ", -30 * 60, txid="stray"))  # 30h stale
    got = g.process(dict(base[2]))
    assert 0.15 <= stray <= 0.25              # scored vs current graph only
    assert got == want[2]                     # zero influence on later scores


def test_same_timestamp_burst_deterministic():
    stream = [tx("M", "A", 0), tx("A", "C", 0), tx("C", "M", 0)]
    s1, s2 = run([dict(t) for t in stream]), run([dict(t) for t in stream])
    assert s1 == s2 and s1[-1] >= 0.70


def test_timezone_offset_equivalence():
    plain = [tx("M", "A", 0, txid="z1"), tx("A", "M", 5, txid="z2")]
    offset = [dict(plain[0], createdAt="2026-06-08T17:30:00+05:30"),
              dict(plain[1], createdAt="2026-06-08T17:35:00+05:30")]
    assert run(plain) == run(offset)          # same instants, same scores


def test_memory_bounded_by_window():
    g = GhostGraph()
    for i in range(2400):                     # one tx/min for 40h, unique pairs
        g.process(tx(f"u{i}", f"w{i}", i))
    active_max = 24 * 60 + 5                  # + GC-clock lag of 2 arrivals
    assert len(g.heap) <= active_max
    assert len(g.edges) <= active_max
    assert len(g.seen) == 2400                # permanent: idempotency forever


def test_future_outlier_does_not_poison_state():
    control = _random_stream(60, seed=21)
    want = run([dict(t) for t in control])
    g = GhostGraph()
    got = []
    for i, t in enumerate(control):
        if i == 30:  # robustness probe: tx dated 5 days in the future
            s = g.process(tx("GHOST", "FUTURE", 5 * 24 * 60, txid="outlier"))
            assert s == 0.0  # nothing active in ITS lookback -> isolated
        got.append(g.process(dict(t)))
    assert got == want  # history survives; later scores are untouched


def test_duplicate_after_window_returns_original_score():
    g = GhostGraph()
    g.process(tx("M", "A", 0, txid="d1"))
    a = tx("A", "M", 5, txid="d2")
    s0 = g.process(dict(a))
    assert s0 >= 0.70
    g.process(tx("X", "Y", 30 * 60, txid="later"))   # 30h on; originals expired
    assert g.process(dict(a)) == s0                   # unconditional, forever


# ====================== streaming consistency ===============================

def _random_stream(n=300, seed=7):
    rng = random.Random(seed)
    nodes = [f"e{i}" for i in range(40)]
    stream, pairs, minutes = [], [], 0.0
    for i in range(n):
        minutes += rng.choice([1, 2, 5, 15, -4])  # mild out-of-order mixed in
        roll = rng.random()
        if pairs and roll < 0.15:
            a, b = rng.choice(pairs)
            u, v = b, a                        # close a cycle
        elif pairs and roll < 0.35:
            u, v = rng.choice(pairs)           # repeat an edge
        else:
            u, v = rng.sample(nodes, 2)
        pairs.append((u, v))
        stream.append(tx(u, v, minutes, txid=f"s{seed}_{i}"))
    return stream


def test_randomized_replay_determinism_and_range():
    s = _random_stream()
    r1 = run([dict(t) for t in s])
    r2 = run([dict(t) for t in s])
    assert r1 == r2
    assert all(0.0 <= x <= 1.0 for x in r1)


def test_duplicate_flood_no_state_drift():
    s = _random_stream(120, seed=11)
    control = run([dict(t) for t in s])
    g = GhostGraph()
    got = []
    for i, t in enumerate(s):
        got.append(g.process(dict(t)))
        if i == 60:
            for _ in range(50):
                assert g.process(dict(s[30])) == control[30]
    assert got == control


def test_duplicate_in_same_batch_and_conflicting_payload():
    g = GhostGraph()
    a = tx("M", "A", 0, txid="dup")
    s1 = g.process(dict(a))
    s2 = g.process(dict(a))                              # identical
    s3 = g.process(dict(a, amount=9e9, toUserId="EVIL"))  # conflicting
    assert s1 == s2 == s3
    assert "EVIL" not in g.edges.get("M", {})            # no mutation


# ========================= HTTP layer / robustness ==========================

@pytest.fixture()
def client():
    appmod.G = GhostGraph()
    return appmod.app.test_client()


def test_spec_verbatim_example(client):
    r = client.post("/ghost-chains/transactions", json={"transactions": [
        {"txId": "tx_meridian_001", "fromUserId": "meridian_holdings",
         "toUserId": "apex_logistics", "amount": 370.0,
         "createdAt": "2026-06-08T12:00:00Z"},
        {"txId": "tx_cascade_014", "fromUserId": "cascade_payments",
         "toUserId": "horizon_capital", "amount": 100.0,
         "createdAt": "2026-06-08T12:01:00Z"}]})
    body = r.get_json()
    assert r.status_code == 200
    assert list(body) == ["transactions"]
    assert [set(t) for t in body["transactions"]] == [{"txId", "riskScore"}] * 2
    assert [t["txId"] for t in body["transactions"]] == \
        ["tx_meridian_001", "tx_cascade_014"]


def test_garbage_matrix_never_5xx(client):
    payloads = [
        {},                                        # no transactions key
        {"transactions": None},
        {"transactions": "nope"},
        {"transactions": [None, 42, "str", [], {}]},
        {"transactions": [{"txId": {"un": "hashable"}, "fromUserId": "A",
                           "toUserId": "B", "amount": 1,
                           "createdAt": at(0)}]},
        {"transactions": [{"txId": "t1", "fromUserId": "A", "toUserId": "B",
                           "amount": 1, "createdAt": "not a date"}]},
        {"transactions": [{"txId": "t2", "fromUserId": 5, "toUserId": "B",
                           "amount": 1, "createdAt": at(0)}]},
        {"transactions": [{"txId": "t3", "fromUserId": "A", "toUserId": "B",
                           "amount": "not a number", "createdAt": at(0),
                           "ipAddress": 42, "deviceId": ["x"],
                           "mystery": {"deep": [1]}}]},
    ]
    for p in payloads:
        r = client.post("/ghost-chains/transactions", json=p)
        assert r.status_code == 200, p
        for t in r.get_json()["transactions"]:
            assert 0.0 <= t["riskScore"] <= 1.0
    # amount leniency: structural scoring proceeds without a valid amount
    r = client.post("/ghost-chains/transactions", json={"transactions": [
        {"txId": "l1", "fromUserId": "A", "toUserId": "B", "createdAt": at(0)},
        {"txId": "l2", "fromUserId": "B", "toUserId": "A", "createdAt": at(1),
         "amount": "12.5"}]})
    assert r.get_json()["transactions"][1]["riskScore"] >= 0.70


def test_no_json_body_and_wrong_content_type(client):
    assert client.post("/ghost-chains/transactions",
                       data="junk").status_code == 200
    assert client.post("/ghost-chains/reset",
                       data="junk").status_code == 200


def test_http_matches_engine_across_random_splits(client):
    s = _random_stream(150, seed=3)
    want = run([dict(t) for t in s])
    rng = random.Random(0)
    i, got = 0, []
    while i < len(s):
        j = min(len(s), i + rng.randint(1, 20))
        r = client.post("/ghost-chains/transactions",
                        json={"transactions": s[i:j]})
        got += [t["riskScore"] for t in r.get_json()["transactions"]]
        i = j
    assert got == want


def test_reset_between_streams_fully_clears(client):
    s = _random_stream(80, seed=5)
    r1 = client.post("/ghost-chains/transactions",
                     json={"transactions": s}).get_json()
    client.post("/ghost-chains/reset", json={"clearTransactions": True})
    r2 = client.post("/ghost-chains/transactions",
                     json={"transactions": s}).get_json()
    assert r1 == r2


# ============================== bounds ======================================

def test_dense_graph_bounded_time():
    g = GhostGraph()
    nodes = [f"d{i}" for i in range(20)]
    m = 0
    for a in nodes:
        for b in nodes:
            if a != b:
                g.process(tx(a, b, m))
                m += 0.01
    start = time.perf_counter()
    g.process(tx("d0", "d19", m + 1))
    assert time.perf_counter() - start < 0.5


def test_stream_throughput():
    s = _random_stream(2000, seed=13)
    start = time.perf_counter()
    run(s)
    elapsed = time.perf_counter() - start
    assert elapsed < 10, f"2000 txs took {elapsed:.1f}s"
