# Ghost Chains — Phase 1 Design Spec

Date: 2026-08-22. Status: approved for implementation.
Stack: Python 3 + Flask, in-memory state, no graph libraries.
Everything lives in `./ghost_chains/`.

## 1. Goal

Real-time AML risk scoring service. Each transaction is an edge `u→v` in a
streaming directed multigraph with a 24-hour event-time lookback window. The
risk score reflects how much the new edge increases the graph's capacity for
recurring flow: cycles ≫ convergence ≫ fan-in ≫ extension ≫ isolated.

Scoring is relative ranking, not calibration. What must hold: the category
ordering is monotone, gaps between categories are meaningful, and identical
input after a reset yields byte-identical output.

## 2. Files

```
ghost_chains/
  SPEC.md            # this file
  app.py             # Flask endpoints, global lock, request plumbing
  graph.py           # GhostGraph: state, eviction, scoring (all logic)
  test_graph.py      # pytest: ordering + property tests
  requirements.txt   # flask, gunicorn, pytest
  Procfile           # web: gunicorn app:app --workers 1 --threads 8
```

One worker process; a global `threading.Lock` around all state access.
`# ponytail: global lock — per-structure locks only if throughput ever matters`

## 3. Endpoints

Exact wire shapes (field names verbatim from the challenge doc):

**GET `/ghost-chains/health`** → `200`
```json
{ "status": "ok" }
```

**POST `/ghost-chains/reset`** — request `{ "clearTransactions": true }` → `200`
```json
{ "clearTransactions": true }
```
Reinitializes ALL state (graph, indexes, idempotency map, event clock).

**POST `/ghost-chains/transactions`** — request:
```json
{ "transactions": [ { "txId": "tx_meridian_001", "fromUserId": "meridian_holdings",
    "toUserId": "apex_logistics", "amount": 370.0,
    "createdAt": "2026-06-08T12:00:00Z",
    "ipAddress": "optional", "deviceId": "optional" } ] }
```
→ `200`, same order, wrapped in the same top-level key:
```json
{ "transactions": [ { "txId": "tx_meridian_001", "riskScore": 0.0 } ] }
```
Required tx fields: `txId` (string), `fromUserId`, `toUserId`, `amount`
(number), `createdAt` (ISO 8601). Optional: `ipAddress`, `deviceId`.
Process strictly in request order; response preserves input ordering.

Unknown fields on any transaction: ignored. Missing optional fields
(`ipAddress`, `deviceId`): fine. Missing **required** field (`txId`,
`fromUserId`, `toUserId`, `amount`, `createdAt`) or unparseable `createdAt`:
score `0.0`, no state mutation, batch continues — never a 5xx.

## 4. State

```python
edges:    dict[u][v] -> list[(created_ts, txId)]   # forward multigraph
redges:   dict[v][u] -> int                        # reverse adjacency, edge-copy count
window:   collections.deque[(created_ts, txId, u, v, ip, device)]  # eviction order (heap if out-of-order arrivals)
seen:     dict[txId] -> (created_ts, riskScore)    # idempotency
clock:    float  # max createdAt seen so far (event time, epoch seconds)
by_ip:    dict[ip] -> dict[userId] -> count        # phase-2 prep, unused in scoring
by_dev:   dict[deviceId] -> dict[userId] -> count  # phase-2 prep, unused in scoring
records:  dict[txId] -> full tx dict               # phase-3 prep (amounts), evicted with window
```

Timestamps: parse ISO 8601 (`Z` and offset forms) to epoch seconds.

### Event clock and eviction

- `clock = max(clock, tx.createdAt)` on each arrival. Never wall-clock —
  the evaluator replays synthetic timestamps.
- **Active window:** a transaction is active iff `createdAt > clock − 24h`
  (STRICT: exactly-24h-old is expired).
- Before scoring each transaction: advance clock, then evict every expired
  entry — decrement edge-copy counts, delete edges at zero, delete empty
  adjacency entries, remove from `by_ip`/`by_dev`/`records`/`seen`.
  Expired history must be unreachable by any search.
- Out-of-order arrival with `createdAt` already outside the window: score it
  against the current active graph as usual, but do NOT insert its edge.
- Out-of-order arrival within the window: score and insert normally (it does
  not advance the clock).

### Idempotency

- Same `txId` seen again (identical OR conflicting payload): return the
  original score, mutate nothing. Guaranteed within the active window;
  `seen` entries are evicted with the window to keep memory bounded.

### Reset

Rebuilds every structure from scratch. After reset, replaying the same
stream must produce byte-identical scores.

## 5. Scoring model

For edge `u→v`, after eviction, before insertion. All searches are bounded:
depth cap `D = 6` hops, visited-node cap `N = 2000`, path-count cap `P = 8`
(counts saturate — exactness beyond 8 paths never changes a score).
`# ponytail: caps are tunables, not physics`

**Reachability primitive:** one reverse-BFS from `u` over `redges` yields
`anc_u = ancestors(u) ∪ {u}` (every node that reaches `u`). Cycle test is
then just `v ∈ anc_u`.

Classification, first match wins:

| # | Tier | Test | Score |
|---|---|---|---|
| 0 | Self-loop | `u == v` | `0.10` fixed (degenerate cycle; minimal but defined) |
| 1 | **Return / cycle** | `v ∈ anc_u` (v already reaches u — edge closes ≥1 cycle) | `0.70 + 0.25·(1 − 2^−(c−1))` where `c` = distinct simple cycles through **v** after insertion = (# distinct simple paths `v⇝u`, DFS-bounded) + (# existing distinct simple cycles through `v`). Ex4: c=1 → 0.70. Ex5: c=2 → 0.825. |
| 2 | Repeat edge | `edges[u][v]` already non-empty | `0.20 + 0.05·(1 − 2^−(k−1))`, `k` = prior copies. A repeat mildly increases recurring-flow capacity; it is not a no-op and not full convergence. |
| 3 | **Convergence** | `anc_v_before ∩ anc_u ≠ ∅` where `anc_v_before` = ancestors of v via existing edges (a common source now reaches v by ≥2 routes) | `0.45 + 0.10·(1 − 2^−(m−1))`, `m` = number of common-ancestor nodes in the intersection. Ex3: m=1 → 0.45. |
| 4 | Fan-in | v has ≥1 existing in-edge from a source ≠ u (unrelated sources converging on v — “fans into the same destination”) | `0.15 + 0.10·(1 − 2^−s)`, `s` = distinct existing in-neighbors of v. Caps at 0.25. |
| 5 | Extension | u or v already exists in the graph | `0.15`. Ex2. |
| 6 | Isolated | both u and v are new nodes | `0.05`. Ex1. |

Bands: isolated .05 < extension .15 < {fan-in, repeat} .20–.25 <
convergence .45–.55 < return .70–.95. Fan-in and repeat deliberately share a
band (similar suspicion, different phenomena; no mandated ordering between
them). The mandated orderings never cross a band boundary. All in [0,1].

After scoring: insert the edge (unless outside window), update all indexes,
record in `seen`.

**Required ordering (from the brief) that this yields:**
Ex1 (.05) < Ex2 (.15) < Ex3 (.45) < Ex4 (.70) < Ex5 (.825) — with the
mandated “meaningful” gaps Ex4−Ex2 = .55 and Ex5−Ex4 = .125.

## 6. Phase 2/3 forward-compat (prep only, no scoring impact)

- Store `amount`, `ipAddress`, `deviceId` in `records` from day one.
- Maintain `by_ip` / `by_dev` (identity indexes) on insert/evict.
- Scoring stays a single `structural_score()`; when Phase 2 lands, add an
  identity term and combine with structural weight dominant, so Phase 1
  rankings survive. No combiner framework until then.

## 7. Tests (`test_graph.py`)

1. **Ladder:** run the five example streams (reset between each); assert
   `Ex1 < Ex2 < Ex3 < Ex4 < Ex5`, `Ex4 − Ex2 ≥ 0.3`, `Ex5 − Ex4 ≥ 0.1`.
2. **Window boundary:** cycle whose closing evidence is an edge exactly
   24h old → scores as non-cycle tier; 1 second inside → cycle tier.
3. **Idempotency:** resubmit a txId mid-stream (identical and conflicting
   payloads) → original score, and later scores are unaffected.
4. **Reset determinism:** same stream twice with reset between → identical
   score sequences.
5. **Batch split:** one batch vs same txs split across requests → identical.
6. **Robustness:** missing optionals, unknown fields, malformed tx → 200,
   malformed scores 0.0, batch continues.
7. **Range:** all scores in [0.0, 1.0]; self-loop returns 0.10.

Tests drive `GhostGraph` directly plus a couple of Flask test-client checks
for endpoint shapes.

## 8. Diagnostics mapping (for debugging after evaluation)

- `STRUCTURAL_DEVIATION` → look at tier ordering, cycle counting, caps.
- `TEMPORAL_DEVIATION` → look at eviction, boundary strictness, clock.
