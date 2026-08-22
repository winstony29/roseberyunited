"""
Kan Chiong Delivery Driver
==========================

Earliest-arrival routing on a road network with time-dependent, directional
obstructions, where waiting at a node is forbidden.

Design notes
------------
* All time is exact rational arithmetic (``fractions.Fraction``), measured in
  seconds since departure.  There are no floating-point tolerances anywhere in
  the clock logic, so an obstruction boundary can never be missed or
  double-counted through rounding.
* Each directed arc gets a piecewise-constant speed timeline built once up
  front, queried by binary search.
* Search states hold a back-pointer, not a path list; the route is
  reconstructed once at the end.
"""

from __future__ import annotations

import heapq
import json
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from fractions import Fraction

# ---------------------------------------------------------------------------
# Interpretation flags
#
# The specification does not settle any of the following, and none of the four
# published examples distinguishes the alternatives.  Each value below is a
# deliberate reading, isolated here so it can be changed in one line.
# ---------------------------------------------------------------------------

# How several obstructions active on the same arc at the same instant combine.
#   "min"      -> slowest active constraint wins        (default)
#   "product"  -> factors multiply, as independent slowdowns
OVERLAP_RULE = "min"

# What happens when speed drops to zero *while already on* an arc.  Entry into
# a zero-speed arc is always refused; Example 4 settles that.  This flag only
# governs a block that begins mid-traversal.
#   "wait"     -> stall on the arc and resume when it lifts   (default)
#   "forbid"   -> the traversal is not available at all
MID_EDGE_BLOCK = "wait"

# How a non-integral total duration is reported.  Every published example is a
# whole number of seconds, so this only fires on fractional speed factors.
#   "auto"     -> integer when exact, otherwise a float       (default)
#   "round"    -> nearest whole second
#   "ceil"     -> next whole second
DURATION_OUTPUT = "auto"

# Obstruction windows are half-open: [start_time, end_time).  Example 3 proves
# the start is inclusive; the end is untested by any example, and half-open is
# the standard complement.  Not exposed as a flag because a closed interval
# would only differ on a measure-zero set of instants.

_ONE = Fraction(1)
_ZERO = Fraction(0)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _offset_seconds(stamp: datetime, origin: datetime) -> Fraction:
    """Exact seconds from origin to stamp, as a Fraction."""
    delta = stamp - origin
    return (
        Fraction(delta.days) * 86400
        + Fraction(delta.seconds)
        + Fraction(delta.microseconds, 1_000_000)
    )


def _as_fraction(value) -> Fraction:
    # ``bool`` subclasses ``int``, so this guard must precede the int branch:
    # a JSON true/false is malformed input, not a number, and coercing it
    # silently to 1 or 0 would hide the upstream mistake.
    if isinstance(value, bool):
        raise TypeError(f"expected a number, got {value!r}")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    return Fraction(str(value))


def _format_time(stamp: datetime) -> str:
    text = stamp.isoformat()
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


# ---------------------------------------------------------------------------
# Speed timeline for one directed arc
# ---------------------------------------------------------------------------


def _combine(factors) -> Fraction:
    if not factors:
        return _ONE
    if OVERLAP_RULE == "product":
        result = _ONE
        for factor in factors:
            result *= factor
        return result
    return min(factors)


class Timeline:
    """Piecewise-constant speed factor over time for a single directed arc.

    ``points[i]`` opens a segment whose factor is ``factors[i]`` and which runs
    until ``points[i + 1]``.  Before ``points[0]`` and after ``points[-1]`` the
    arc is clear, so the factor is 1.
    """

    __slots__ = ("points", "factors")

    def __init__(self, windows):
        bounds = sorted({edge for window in windows for edge in window[:2]})
        self.points = bounds
        self.factors = []
        for index, low in enumerate(bounds):
            if index + 1 == len(bounds):
                self.factors.append(_ONE)  # past every window: clear
                continue
            high = bounds[index + 1]
            middle = (low + high) / 2  # exact, so no boundary ambiguity
            self.factors.append(
                _combine([f for start, end, f in windows if start <= middle < end])
            )

    def query(self, moment):
        """Return (factor from ``moment`` onward, next boundary or None)."""
        index = bisect_right(self.points, moment) - 1
        if index < 0:
            return _ONE, (self.points[0] if self.points else None)
        following = self.points[index + 1] if index + 1 < len(self.points) else None
        return self.factors[index], following


_CLEAR = Timeline([])


# ---------------------------------------------------------------------------
# Crossing a single arc
# ---------------------------------------------------------------------------


def _arrival_after(base, timeline, depart):
    """Arrival time for entering an arc at ``depart``, or None if not possible.

    The arc is treated as ``base`` units of distance consumed at the prevailing
    speed factor, so a factor change part-way across affects only the
    untravelled remainder.
    """
    if not timeline.points:  # arc is never obstructed
        return depart + base

    factor, _ = timeline.query(depart)
    if factor <= 0:
        return None  # may not ENTER a blocked arc
    if base == 0:
        return depart

    remaining = base
    moment = depart
    while True:
        factor, following = timeline.query(moment)

        if factor <= 0:
            if MID_EDGE_BLOCK == "forbid" or following is None:
                return None
            moment = following  # stall on the arc, then resume
            continue

        if following is None:
            return moment + remaining / factor

        progress = (following - moment) * factor
        if progress >= remaining:
            return moment + remaining / factor

        remaining -= progress
        moment = following


# ---------------------------------------------------------------------------
# Static (obstruction-free) shortest paths, used for the heuristic, the
# reachability test and the post-horizon suffix
# ---------------------------------------------------------------------------


def _static_tree(adjacency, end):
    distance = {end: _ZERO}
    parent = {}
    heap = [(_ZERO, end)]
    while heap:
        far, node = heapq.heappop(heap)
        if far > distance[node]:
            continue
        for arc in adjacency.get(node, ()):
            nxt = arc["to"]
            candidate = far + arc["base"]
            if nxt not in distance or candidate < distance[nxt]:
                distance[nxt] = candidate
                parent[nxt] = (arc["edge_id"], node)
                heapq.heappush(heap, (candidate, nxt))
    return distance, parent


def _static_suffix(parent, node, end):
    route = []
    guard = set()
    while node != end:
        if node in guard or node not in parent:
            return None
        guard.add(node)
        edge_id, node = parent[node]
        route.append(edge_id)
    return route


def _route(trace, index):
    route = []
    while index > 0:
        index, edge_id = trace[index]
        route.append(edge_id)
    route.reverse()
    return route


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def _emit_duration(total: Fraction):
    if total.denominator == 1:
        return int(total)
    if DURATION_OUTPUT == "round":
        return int(total + Fraction(1, 2))
    if DURATION_OUTPUT == "ceil":
        return -(-total.numerator // total.denominator)
    return float(total)


def _render_result(origin, total, route):
    duration = _emit_duration(total)
    return {
        "total_duration_sec": duration,
        "arrival_time": _format_time(origin + timedelta(seconds=duration)),
        "path": route,
    }


def _render(origin, total, route):
    return json.dumps(_render_result(origin, total, route))


def _unreachable_result():
    return {"total_duration_sec": None, "arrival_time": None, "path": []}


def _unreachable():
    return json.dumps(_unreachable_result())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def solve_case(request: dict) -> dict:
    start = tuple(request["start_coordinate"])
    end = tuple(request["end_coordinate"])
    origin = _parse_time(request["start_time"])

    if start == end:
        return _render_result(origin, _ZERO, [])

    # --- graph -------------------------------------------------------------
    adjacency = defaultdict(list)
    for order, edge in enumerate(request.get("edges") or ()):
        node1 = tuple(edge["node1"])
        node2 = tuple(edge["node2"])
        base = _as_fraction(edge["base_duration_sec"])
        edge_id = edge["edge_id"]
        adjacency[node1].append(
            {
                "edge_id": edge_id,
                "from": node1,
                "to": node2,
                "base": base,
                "order": order,
            }
        )
        adjacency[node2].append(
            {
                "edge_id": edge_id,
                "from": node2,
                "to": node1,
                "base": base,
                "order": order,
            }
        )

    for arcs in adjacency.values():
        arcs.sort(key=lambda arc: (arc["order"], arc["edge_id"], arc["to"]))

    # --- obstructions ------------------------------------------------------
    windows = defaultdict(list)
    horizon = _ZERO  # instant after which the network is static
    fastest = _ONE  # largest speed factor anywhere, for the heuristic

    for obstruction in request.get("obstructions") or ():
        low = _offset_seconds(_parse_time(obstruction["start_time"]), origin)
        high = _offset_seconds(_parse_time(obstruction["end_time"]), origin)
        if high <= low:
            continue
        factor = _as_fraction(obstruction["speed_factor"])
        key = (
            obstruction["edge_id"],
            tuple(obstruction["edge"]["from"]),
            tuple(obstruction["edge"]["to"]),
        )
        windows[key].append((low, high, factor))
        if high > horizon:
            horizon = high
        if factor > fastest:
            fastest = factor

    timelines = {key: Timeline(entries) for key, entries in windows.items()}
    for arcs in adjacency.values():
        for arc in arcs:
            arc["timeline"] = timelines.get(
                (arc["edge_id"], arc["from"], arc["to"]), _CLEAR
            )

    # --- reachability and heuristic ---------------------------------------
    distance, parent = _static_tree(adjacency, end)
    if start not in distance:
        return _unreachable_result()

    # Admissible lower bound on remaining travel time.  Dividing by the
    # largest speed factor keeps it optimistic even when a factor exceeds 1.
    bounds = {node: far / fastest for node, far in distance.items()}

    # --- multi-label A* over (node, exact arrival time) --------------------
    #
    # Heap entries are (float estimate, exact estimate, tie-break counter,
    # node, trace index, exact arrival).  float() on a Fraction rounds to
    # nearest and is therefore monotone: it can make two distinct values tie,
    # but it can never report them in the wrong order.  Ties fall through to
    # the exact Fraction, so the ordering is exact while nearly every
    # comparison runs at C speed on a float.
    trace = [(-1, None)]
    first = bounds[start]
    heap = [(float(first), first, 0, start, 0, _ZERO)]
    counter = 1
    seen = defaultdict(set)
    static_seen = {}
    best_time = None
    best_route = None

    while heap:
        _, estimate, _, node, index, elapsed = heapq.heappop(heap)

        if best_time is not None and estimate >= best_time:
            break  # nothing queued can improve

        # Fractions are always in lowest terms, so this pair is a faithful and
        # much cheaper stand-in for the value itself.
        key = (elapsed.numerator, elapsed.denominator)
        if key in seen[node]:
            continue
        seen[node].add(key)

        if node == end:
            best_time = elapsed
            best_route = _route(trace, index)
            break

        if elapsed >= horizon:
            # Network is static from here on; the remainder is a plain
            # shortest path, so stop simulating.
            previous = static_seen.get(node)
            if previous is not None and elapsed >= previous:
                continue
            static_seen[node] = elapsed
            suffix = _static_suffix(parent, node, end)
            if suffix is not None:
                candidate = elapsed + distance[node]
                if best_time is None or candidate < best_time:
                    best_time = candidate
                    best_route = _route(trace, index) + suffix
            continue

        for arc in adjacency.get(node, ()):
            nxt = arc["to"]
            if nxt not in distance:
                continue  # can never reach the destination
            arrival = _arrival_after(arc["base"], arc["timeline"], elapsed)
            if arrival is None:
                continue
            estimate_next = arrival + bounds[nxt]
            if best_time is not None and estimate_next >= best_time:
                continue
            trace.append((index, arc["edge_id"]))
            heapq.heappush(
                heap,
                (
                    float(estimate_next),
                    estimate_next,
                    counter,
                    nxt,
                    len(trace) - 1,
                    arrival,
                ),
            )
            counter += 1

    if best_time is None:
        return _unreachable_result()
    return _render_result(origin, best_time, best_route)


def solve(data: str) -> str:
    """Solve one case in the original PDF-compatible function format."""
    request = json.loads(data, parse_float=Fraction)
    return json.dumps(solve_case(request))


def solve_batch(batch: dict) -> dict:
    """Solve the HTTP challenge format: a map from case id to case input."""
    return {case_id: solve_case(case) for case_id, case in batch.items()}


def solve_batch_json(data: str) -> str:
    request = json.loads(data, parse_float=Fraction)
    if "start_coordinate" in request:
        return json.dumps(solve_case(request))
    return json.dumps(solve_batch(request))


if __name__ == "__main__":
    import sys

    print(solve_batch_json(sys.stdin.read()))
