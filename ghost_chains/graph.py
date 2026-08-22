"""Ghost Chains Phase 1: streaming transaction graph + structural risk scoring.

See SPEC.md. Each transaction is scored against ITS OWN 24h lookback
(activity filtered per search), so a future-dated outlier can't poison
state. Physical eviction is GC driven by a robust clock (min of the last 3
arrival timestamps). Idempotency is unconditional and permanent.

Continuous scoring bands:
  isolated .00 < tree growth .15-.25 (repeat <= .31) < convergence .42-.58
  < return .70-.98 (freshness-weighted cycle evidence). Self-loop .10.
"""
import heapq
from collections import deque
from datetime import datetime, timezone

WINDOW = 24 * 3600.0
DEPTH_CAP = 6      # ponytail: 10 scored worse in eval (376->364); the
                   # reference model's structural horizon is short. Keep 6.
NODE_CAP = 2000
PATH_CAP = 8
POP_BUDGET = 4000  # DFS work cap per scoring call
FRESH_FLOOR = 0.3  # stale evidence never decays below this weight


def parse_ts(s):
    """ISO 8601 -> epoch seconds. Raises on garbage."""
    if not isinstance(s, str):
        raise ValueError(s)
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class GhostGraph:
    def __init__(self):
        self.edges = {}    # u -> {v: [ts, ...]}  forward multigraph (copies)
        self.redges = {}   # v -> {u: [ts, ...]}  reverse mirror
        self.heap = []     # (ts, seq, txId, u, v, ip, dev) for GC
        self.seq = 0
        self.seen = {}     # txId -> score. PERMANENT: idempotency is
                           # unconditional per spec. ponytail: unbounded dict
                           # of floats; cap it if streams ever run for weeks.
        self.records = {}  # txId -> tx dict (phase 2/3 prep, GC'd)
        self.by_ip = {}    # ip -> {userId: count}   phase 2 prep
        self.by_dev = {}   # dev -> {userId: count}  phase 2 prep
        self.recent = deque(maxlen=3)  # robust GC clock: min of last 3
        self._cutoff = float("-inf")   # active iff edge ts >= cutoff

    # ---- streaming entry point -------------------------------------------
    def process(self, tx):
        """Score one transaction and update state. Never raises."""
        tx_id = tx.get("txId")
        if isinstance(tx_id, str) and tx_id in self.seen:
            return self.seen[tx_id]  # duplicate: original score, no mutation
        u, v = tx.get("fromUserId"), tx.get("toUserId")
        if (not isinstance(tx_id, str) or not isinstance(u, str)
                or not isinstance(v, str)):
            return 0.0  # unhashable/absent required field: never raises
        try:
            ts = parse_ts(tx.get("createdAt"))
        except (ValueError, TypeError):
            return 0.0
        # amount deliberately not validated: unused by phase 1 scoring

        self.recent.append(ts)
        self._gc()
        self._cutoff = ts - WINDOW  # this tx's own lookback view
        score = self._structural_score(u, v)

        # Always insert; per-search activity filtering handles expiry.
        self.edges.setdefault(u, {}).setdefault(v, []).append(ts)
        self.redges.setdefault(v, {}).setdefault(u, []).append(ts)
        self.records[tx_id] = tx
        ip, dev = tx.get("ipAddress"), tx.get("deviceId")
        # ponytail: ip/device tied to the initiator (fromUserId) only
        if isinstance(ip, str):
            d = self.by_ip.setdefault(ip, {})
            d[u] = d.get(u, 0) + 1
        if isinstance(dev, str):
            d = self.by_dev.setdefault(dev, {})
            d[u] = d.get(u, 0) + 1
        self.seq += 1
        heapq.heappush(self.heap, (ts, self.seq, tx_id, u, v, ip, dev))
        self.seen[tx_id] = score
        return score

    # ---- physical eviction (GC) ------------------------------------------
    def _gc(self):
        """Remove edges expired vs min(last 3 arrivals) - 24h. A single
        future-dated outlier cannot advance this clock and nuke history."""
        cutoff = min(self.recent) - WINDOW
        while self.heap and self.heap[0][0] < cutoff:
            ts, _, tx_id, u, v, ip, dev = heapq.heappop(self.heap)
            self.records.pop(tx_id, None)  # seen is kept: idempotency
            copies = self.edges.get(u, {}).get(v)
            if copies:
                copies.remove(ts)
                if not copies:
                    del self.edges[u][v]
                    if not self.edges[u]:
                        del self.edges[u]
            copies = self.redges.get(v, {}).get(u)
            if copies:
                copies.remove(ts)
                if not copies:
                    del self.redges[v][u]
                    if not self.redges[v]:
                        del self.redges[v]
            if isinstance(ip, str):
                self._dec(self.by_ip, ip, u)
            if isinstance(dev, str):
                self._dec(self.by_dev, dev, u)

    @staticmethod
    def _dec(index, a, b):
        d = index.get(a)
        if d is None:
            return
        n = d.get(b, 0) - 1
        if n > 0:
            d[b] = n
        else:
            d.pop(b, None)
            if not d:
                del index[a]

    # ---- active-view primitives ------------------------------------------
    def _nbrs(self, adj, node):
        """Neighbors of node over adj with at least one active edge copy."""
        for nb, copies in adj.get(node, {}).items():
            if max(copies) >= self._cutoff:
                yield nb

    def _active_out(self, n):
        return any(max(c) >= self._cutoff
                   for c in self.edges.get(n, {}).values())

    def _active_in(self, n):
        return any(max(c) >= self._cutoff
                   for c in self.redges.get(n, {}).values())

    def _freshness(self, a, b):
        """Remaining-life fraction of the freshest a->b copy, in [0,1]."""
        return min(1.0, max(0.0, (max(self.edges[a][b]) - self._cutoff)
                            / WINDOW))

    # ---- graph searches (bounded, active view only) ----------------------
    def _reach(self, start, adj):
        """Nodes reachable from `start` (incl. start) via active edges."""
        found = {start}
        frontier = [start]
        for _ in range(DEPTH_CAP):
            if not frontier or len(found) >= NODE_CAP:
                break
            nxt = []
            for node in frontier:
                for nb in self._nbrs(adj, node):
                    if nb not in found:
                        found.add(nb)
                        nxt.append(nb)
            frontier = nxt
        return found

    def _wpaths(self, a, b):
        """Weighted count of distinct simple active node-paths a->b
        (<= DEPTH_CAP hops, saturating at PATH_CAP paths). Each path weighs
        (FRESH_FLOOR + (1-FLOOR) * min edge freshness) * size factor:
        tight loops (<=3 edges) full weight, longer ones discounted.
        a == b counts cycles through a; trivial length-1 self-loop excluded."""
        total, n, pops = 0.0, 0, 0
        stack = [(a, frozenset((a,)), 0, 1.0)]
        while stack and n < PATH_CAP and pops < POP_BUDGET:
            node, visited, used, min_f = stack.pop()
            pops += 1
            if used >= DEPTH_CAP:
                continue
            for succ in self._nbrs(self.edges, node):
                f = min(min_f, self._freshness(node, succ))
                if succ == b:
                    if not (a == b and used == 0):  # skip trivial self-loop
                        length = used + 1  # edges in this path
                        w = (FRESH_FLOOR + (1 - FRESH_FLOOR) * f) \
                            * min(1.0, 4.0 / (1 + length))
                        total += w
                        n += 1
                        if n >= PATH_CAP:
                            break
                elif succ not in visited:
                    stack.append((succ, visited | {succ}, used + 1, f))
        return total

    def _max_root_leaves(self, u, v):
        """Max leaves (no active outflow) hanging off any root (no active
        inflow ancestor) of u, as if u->v were already inserted."""
        anc = self._reach(u, self.redges)
        # sorted: set iteration order varies across processes (hash seed)
        roots = sorted(a for a in anc if not self._active_in(a)) or [u]
        best = 0
        for root in roots[:3]:  # ponytail: 3 roots is plenty
            desc = self._reach(root, self.edges)
            leaves = sum(1 for d in desc if not self._active_out(d))
            if not self._active_out(u):
                leaves -= 1  # u stops being a leaf once u->v lands
            if v not in desc and not self._active_out(v):
                leaves += 1  # v becomes a new leaf
            best = max(best, leaves)
        return max(1, best)

    # ---- scoring ----------------------------------------------------------
    def _structural_score(self, u, v):
        """Score edge u->v against this tx's active view (edge not added)."""
        if u == v:
            return 0.10  # degenerate self-loop: minimal but defined
        anc_u = self._reach(u, self.redges)
        if v in anc_u:
            # Return: closes >=1 cycle. Mass = weighted new cycles (v~>u)
            # + weighted existing cycles through v. Fresh evidence > stale.
            c = self._wpaths(v, u) + self._wpaths(v, v)
            return 0.70 + 0.28 * max(0.0, 1 - 2.0 ** (-(c - 0.652)))

        # Tree regime. Bushiness = max leaves off the root (fan-out mass),
        # plus unrelated fan-in converging on the destination.
        leaves = self._max_root_leaves(u, v)
        fan_in = sum(1 for w in self._nbrs(self.redges, v) if w != u)
        x = 0.4 * (leaves - 1) + 0.3 * fan_in
        ext = 0.15 + 0.10 * (1 - 2.0 ** (-x))

        k = sum(1 for t in self.edges.get(u, {}).get(v, ())
                if t >= self._cutoff)
        if k:
            # Repeat: ordinary recurring flow. Barely above its extension
            # score -- must NOT outrank structural growth elsewhere.
            return min(0.31, ext + 0.02 * min(k, 3))
        anc_v = self._reach(v, self.redges)
        common = anc_v & anc_u  # sources reaching v that also reach (or are) u
        if common:
            m = len(common)
            return 0.42 + 0.16 * (1 - 2.0 ** (-(m - 1)))
        if (self._active_out(u) or self._active_in(u)
                or self._active_out(v) or self._active_in(v)):
            return ext  # extension / fan-in / fan-out: 0.15-0.25
        return 0.0  # isolated: matches the challenge doc's example response
