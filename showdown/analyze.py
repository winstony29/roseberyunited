#!/usr/bin/env python3
"""Post-match analysis. Input: match JSON from /matches/<runId>?download=1.

Usage: python analyze.py match.json [--me <player_id>]

Emits a per-hand table, chips grouped by (our-strength-bucket, action), and the
5 biggest losing pots. Robust to schema variation: we probe a few common key
names since the exact download format isn't pinned in the spec.
"""

import argparse
import json
import sys
from collections import defaultdict


def _get(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d:
            return d[k]
    return default


def bucket(n):
    if n is None:
        return "?"
    if n >= 12:
        return "12-13"
    if n >= 10:
        return "10-11"
    if n >= 6:
        return "6-9"
    return "1-5"


def our_actions(hand, me):
    acts = _get(hand, "actions", "action_log", default=[]) or []
    return [a.get("action") for a in acts
            if a.get("player") == me or a.get("seat") == me or a.get("player_id") == me]


def guess_me(match):
    players = _get(match, "players", "player_ids", default=[])
    if isinstance(players, dict):
        players = list(players.keys())
    return players[0] if players else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("match_json")
    ap.add_argument("--me", default=None, help="our player id/seat")
    args = ap.parse_args()

    with open(args.match_json) as f:
        match = json.load(f)

    me = args.me or guess_me(match)
    hands = _get(match, "hands", "history", "rounds", default=[]) or []

    rule = _get(match, "table_rule", default="?")
    leg = _get(match, "leg_number", default=None)
    print(f"me={me}  hands={len(hands)}  table_rule={rule}  leg={leg}\n")
    header = f"{'#':>3} {'our':>4} {'comm':>4} {'opp':>4} {'delta':>7}  actions"
    print(header)
    print("-" * len(header))

    by_bucket_action = defaultdict(lambda: [0, 0])  # (bucket, action) -> [chips, count]
    losses = []  # (delta, hand_index, detail)

    for i, hand in enumerate(hands):
        ours = _get(hand, "my_number", "our_number")
        comm = _get(hand, "community", "community_number")
        # opponent number: whatever dealt number isn't ours
        opp = None
        dealt = _get(hand, "dealt", "numbers", default={})
        if isinstance(dealt, dict):
            for k, v in dealt.items():
                if k != me:
                    opp = v
        delta = _get(hand, "delta", "chip_delta", "result", default=0) or 0
        acts = our_actions(hand, me)

        print(f"{i:>3} {str(ours):>4} {str(comm):>4} {str(opp):>4} {delta:>7}  {','.join(map(str, acts))}")

        b = bucket(ours)
        last_act = acts[-1] if acts else "?"
        cell = by_bucket_action[(b, last_act)]
        cell[0] += delta
        cell[1] += 1
        if delta < 0:
            losses.append((delta, i, {"our": ours, "comm": comm, "opp": opp, "actions": acts}))

    print("\nchips by (strength bucket, last action):")
    for (b, a), (chips, cnt) in sorted(by_bucket_action.items(), key=lambda x: x[1][0]):
        print(f"  {b:>6} / {a:<6}  chips={chips:>6}  hands={cnt}")

    print("\n5 biggest losing pots:")
    for delta, i, detail in sorted(losses)[:5]:
        print(f"  hand {i}: {delta} chips  {detail}")


if __name__ == "__main__":
    sys.exit(main())
