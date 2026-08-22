"""Ghost Chains Phase 1: streaming transaction graph + structural risk scoring.

See SPEC.md. Event-time 24h window, strict boundary (exactly-24h-old = expired).
Score tiers: isolated .05 < extension .15 < {fan-in, repeat} .20-.25
           < convergence .45-.55 < return .70-.95. Self-loop .10.
"""
import heapq
from datetime import datetime, timezone

WINDOW = 24 * 3600.0
DEPTH_CAP = 6     # ponytail: caps are tunables, not physics
NODE_CAP = 2000
PATH_CAP = 8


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
        self.edges = {}    # u -> {v: copy_count}  forward multigraph
        self.redges = {}   # v -> {u: copy_count}  reverse
        self.heap = []     # (ts, seq, txId, u, v, ip, dev, inserted)
        self.seq = 0
        self.seen = {}     # txId -> score (idempotency; evicted with window)
        self.records = {}  # txId -> tx dict (phase 2/3 prep)
        self.by_ip = {}    # ip -> {userId: count}   phase 2 prep, unused in scoring
        self.by_dev = {}   # dev -> {userId: count}  phase 2 prep, unused in scoring
        self.clock = float("-inf")

    # ---- streaming entry point -------------------------------------------
    def process(self, tx):
        """Score one transaction and update state. Never raises."""
        tx_id = tx.get("txId")
        if tx_id in self.seen:
            return self.seen[tx_id]  # duplicate: original score, no mutation
        u, v = tx.get("fromUserId"), tx.get("toUserId")
        amount = tx.get("amount")
        if (not isinstance(tx_id, str) or not isinstance(u, str)
                or not isinstance(v, str)
                or isinstance(amount, bool)
                or not isinstance(amount, (int, float))):
            return 0.0
        try:
            ts = parse_ts(tx.get("createdAt"))
        except (ValueError, TypeError):
            return 0.0

        self.clock = max(self.clock, ts)
        self._evict()
        score = self._structural_score(u, v)

        inserted = ts > self.clock - WINDOW  # strict window boundary
        if inserted:
            self.edges.setdefault(u, {})[v] = self.edges.get(u, {}).get(v, 0) + 1
            self.redges.setdefault(v, {})[u] = self.redges.get(v, {}).get(u, 0) + 1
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
        heapq.heappush(self.heap, (ts, self.seq, tx_id, u, v,
                                   tx.get("ipAddress"), tx.get("deviceId"), inserted))
        self.seen[tx_id] = score
        return score

    # ---- eviction ---------------------------------------------------------
    def _evict(self):
        cutoff = self.clock - WINDOW
        while self.heap and self.heap[0][0] <= cutoff:
            _, _, tx_id, u, v, ip, dev, inserted = heapq.heappop(self.heap)
            self.seen.pop(tx_id, None)
            self.records.pop(tx_id, None)
            if not inserted:
                continue
            self._dec(self.edges, u, v)
            self._dec(self.redges, v, u)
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

    # ---- graph searches (bounded) ----------------------------------------
    def _ancestors(self, start):
        """Nodes that reach `start` (incl. start). BFS over redges, capped."""
        found = {start}
        frontier = [start]
        for _ in range(DEPTH_CAP):
            if not frontier or len(found) >= NODE_CAP:
                break
            nxt = []
            for node in frontier:
                for pred in self.redges.get(node, ()):
                    if pred not in found:
                        found.add(pred)
                        nxt.append(pred)
            frontier = nxt
        return found

    def _count_paths(self, a, b):
        """Distinct simple node-paths a->b (forward edges), <=DEPTH_CAP hops,
        saturating at PATH_CAP. a == b counts distinct cycles through a."""
        count = 0
        stack = [(a, {a}, 0)]
        while stack and count < PATH_CAP:
            node, visited, used = stack.pop()
            if used >= DEPTH_CAP:
                continue
            for succ in self.edges.get(node, ()):
                if succ == b:
                    count += 1
                    if count >= PATH_CAP:
                        break
                elif succ not in visited:
                    stack.append((succ, visited | {succ}, used + 1))
        return count

    # ---- scoring ----------------------------------------------------------
    def _structural_score(self, u, v):
        """Score edge u->v against current active graph (edge not yet added)."""
        if u == v:
            return 0.10  # degenerate self-loop: minimal but defined
        anc_u = self._ancestors(u)
        if v in anc_u:
            # Return: closes >=1 cycle. c = new cycles + existing cycles thru v.
            c = max(1, self._count_paths(v, u) + self._count_paths(v, v))
            return 0.70 + 0.25 * (1 - 2.0 ** (-(c - 1)))
        k = self.edges.get(u, {}).get(v, 0)
        if k:
            # Repeat edge: mild recurring-flow bump, not a no-op.
            return 0.20 + 0.05 * (1 - 2.0 ** (-(k - 1)))
        anc_v = self._ancestors(v)
        common = anc_v & anc_u  # sources reaching v that also reach (or are) u
        if common:
            m = len(common)
            return 0.45 + 0.10 * (1 - 2.0 ** (-(m - 1)))
        s = len(self.redges.get(v, ()))
        if s:
            # Fan-in: unrelated sources converging on v.
            return 0.15 + 0.10 * (1 - 2.0 ** (-s))
        if (u in self.edges or u in self.redges
                or v in self.edges or v in self.redges):
            return 0.15  # extension
        return 0.05  # isolated
