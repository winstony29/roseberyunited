"""Rule learning: convergence, generalisation, unbiasedness, robustness."""

import itertools
import random

import equity
import ruleset


# --- synthetic showdown generators (ground-truth rules) ---

def std_winner(a, b, c):
    """Standard: pair(n==c) beats non-pair; else higher. 0 => tie."""
    r = equity._cmp(a, b, c)
    return a if r == 1.0 else (b if r == 0.0 else 0)


def lower_wins(a, b, c):
    """Inverted: lower number wins, no pair rule. (rule NOT in real play)"""
    if a == b:
        return 0
    return a if a < b else b


def odd_beats_even(a, b, c):
    """Odd beats even; within a parity group higher wins. (illustrative only)"""
    if a == b:
        return 0
    ao, bo = a % 2, b % 2
    if ao != bo:
        return a if ao == 1 else b
    return a if a > b else b


def make_recent_hands(rule, deals):
    """deals: list of (a,b,c) -> recent_hands entries in a plausible payload shape."""
    hands = []
    for a, b, c in deals:
        w = rule(a, b, c)
        win_seat = 0 if w == a else (1 if w == b else None)
        hands.append({
            "community_number": c,
            "shown": [{"seat": 0, "number": a}, {"seat": 1, "number": b}],
            "winner_seat": win_seat,
            "result": "tie" if w == 0 else "win",
        })
    return hands


def true_equity(rule, n, c):
    return sum(
        1.0 if rule(n, m, c) == n else (0.5 if rule(n, m, c) == 0 else 0.0)
        for m in range(1, 14)
    ) / 13.0


def setup_function(_):
    ruleset._reset()
    ruleset._CACHE_DIR = "/nonexistent-test-cache"  # no disk load/save in tests


# --- tests ---

def test_zero_data_falls_back_to_standard_prior():
    ruleset._reset()
    for n in range(1, 14):
        for c in range(1, 14):
            assert ruleset.equity_post("cn", [], n, c) == equity.equity_post(n, c)
    assert ruleset.equity_pre("cn", None, 7) == equity.equity_pre(7)


def test_learns_lower_wins_from_scattered_showdowns():
    """THE MARA LESSON: ~6-10 showdowns, each at a DIFFERENT community, must be
    enough to flip to 'lower wins'. Community-independent pooling + monotone
    extrapolation makes this work."""
    ruleset._reset()
    # 7 showdowns at 7 different communities (mimics a real leg's sparse data)
    deals = [(9, 8, 11), (10, 7, 9), (12, 9, 4), (7, 6, 4),
             (9, 5, 11), (8, 6, 5), (11, 3, 2)]
    rh = make_recent_hands(lower_wins, deals)
    ruleset.ingest("lower", rh)
    # 1 (nuts under lower-wins) must read high, 13 (trash) must read low,
    # even though NEITHER 1 nor 13 appears in any showdown -> extrapolation.
    e1 = ruleset.equity_post("lower", rh, 1, 7)
    e13 = ruleset.equity_post("lower", rh, 13, 7)
    assert e1 > 0.7, e1
    assert e13 < 0.3, e13
    assert e1 > e13


def test_monotone_extrapolation_fills_unseen_numbers():
    """Numbers never seen in a showdown still get a sensible read from the trend."""
    ruleset._reset()
    # chain 5<6<7<8<9<10 at community 1 (so no number pairs the board)
    deals = [(i, i + 1, 1) for i in range(5, 10)]
    rh = make_recent_hands(lower_wins, deals)
    ruleset.ingest("lower", rh)
    # 1,2 (unseen) should beat a mid card 7 under lower-wins via extrapolation
    assert ruleset.result("lower", 1, 7, 1) == 1.0
    assert ruleset.result("lower", 13, 7, 1) == 0.0


def test_policy_values_low_cards_after_learning_lower_wins():
    """End-to-end: after ~6 lower-wins showdowns, decide() should call/raise a low
    card (the nuts) pre-reveal instead of folding it. The Mara/obsidian fix."""
    import policy
    ruleset._reset()
    deals = [(9, 8, 11), (10, 7, 9), (12, 9, 4), (7, 6, 4),
             (9, 5, 11), (8, 6, 5), (11, 3, 2)]
    rh = make_recent_hands(lower_wins, deals)
    req = dict(table_rule="obsidian", recent_hands=rh, your_number=1,
              community_number=None, round="pre_reveal", pot=3, to_call=1,
              min_raise_to=4, max_raise_to=200, starting_stack=200,
              your_stack=199, your_seat=0, my_committed_this_hand=1,
              players=[{"seat": 0, "bet_this_round": 1, "stack": 199},
                       {"seat": 1, "bet_this_round": 2, "stack": 198}])
    d = policy.decide(req)
    assert d["action"] in ("call", "raise"), d  # low card is now a value hand


def test_unbiased_on_standard_rule():
    ruleset._reset()
    deals = [(a, b, c) for a in range(1, 14) for b in range(1, 14)
             if a != b for c in range(1, 14)]
    rh = make_recent_hands(std_winner, deals)
    # full coverage of the standard rule -> learned equity matches phase-1 tables
    for n in range(1, 14):
        for c in range(1, 14):
            learned = ruleset.equity_post("std", rh, n, c)
            assert abs(learned - equity.equity_post(n, c)) < 1e-9, (n, c, learned)


def test_more_showdowns_never_worsens_direction():
    """Feeding more lower-wins showdowns keeps 1 strong and 13 weak (monotone)."""
    ruleset._reset()
    rng = random.Random(7)
    all_deals = [(a, b, c) for a in range(1, 14) for b in range(1, 14)
                 if a != b for c in range(1, 14)]
    rng.shuffle(all_deals)
    for k in (6, 30, 100):
        ruleset._reset()
        rh = make_recent_hands(lower_wins, all_deals[:k])
        e1 = ruleset.equity_post("lower", rh, 1, 5)
        e13 = ruleset.equity_post("lower", rh, 13, 5)
        assert e1 > e13, (k, e1, e13)  # 1 always beats 13 under lower-wins


def test_policy_flips_nuts_and_trash_under_learned_rule():
    """Through decide(): once lower-wins is learned, the low number is the value
    hand and the high number is trash. This is the whole point of phase 2."""
    import policy
    ruleset._reset()
    deals = [(a, b, 8) for a in range(1, 14) for b in range(1, 14) if a != b]
    hist = make_recent_hands(lower_wins, deals)  # full coverage at community 8
    base = dict(table_rule="onyx", round="post_reveal", community_number=8,
                pot=20, to_call=0, min_raise_to=2, max_raise_to=180,
                starting_stack=200, your_seat=0, players=[], recent_hands=hist)
    nuts = policy.decide({**base, "your_number": 1})
    trash = policy.decide({**base, "your_number": 13})
    assert nuts["action"] == "bet"      # 1 is the monster under lower-wins
    assert trash["action"] == "check"   # 13 is trash -> do NOT bet it


def test_malformed_recent_hands_never_throws():
    ruleset._reset()
    garbage = [None, 42, {}, {"community_number": None},
               {"shown": "nope"}, {"shown": [{"seat": 0}]},
               {"community_number": 5, "shown": [{"seat": 0, "number": 7}]}]  # only 1 num
    e = ruleset.equity_post("g", garbage, 9, 9)
    assert 0.0 <= e <= 1.0
    assert e == equity.equity_post(9, 9)  # nothing learnable -> prior


def test_known_codenames_play_correct_rule_from_hand_1():
    """Hardcoded map: known codenames are confident and correct with ZERO
    showdowns, and a low card is the nuts under the lower-wins rule."""
    import policy
    ruleset._reset()
    # standard legs
    assert ruleset.result("verdigris", 13, 4, 7) == 1.0
    assert ruleset.result("cinnabar", 4, 13, 7) == 0.0
    # lower-wins legs: low beats high, pair still beats non-pair
    assert ruleset.result("obsidian", 2, 12, 1) == 1.0
    assert ruleset.result("amaranth", 7, 11, 12) == 1.0
    assert ruleset.result("obsidian", 4, 13, 4) == 1.0  # pair 4 beats 13
    # confident from hand 1 (licenses commitment) for known, not for unknown
    assert ruleset.confidence("obsidian") >= 5
    assert ruleset.confidence("brandnew") == 0
    # the disaster hand now folds: my=12 under lower-wins facing a raise is trash
    d = policy.decide(dict(
        table_rule="obsidian", round="post_reveal", your_number=12,
        community_number=1, your_seat=0, button_seat=1, pot=30, to_call=18,
        min_raise_to=42, max_raise_to=194, starting_stack=200, your_stack=194,
        legal_actions=["fold", "call", "raise"], recent_hands=[],
        players=[{"seat": 0, "bet_this_round": 6}, {"seat": 1, "bet_this_round": 24}],
        current_hand_actions=[{"round": "post_reveal", "seat": 1, "action": "raise", "amount": 24}]))
    assert d["action"] == "fold", d


def test_showdown_can_override_hardcoded_prior():
    """Live learning still wins: if real showdowns contradict the hardcoded rule
    for a codename, the learned edge takes over (protects against a wrong guess)."""
    ruleset._reset()
    # Feed obsidian showdowns that look STANDARD (high wins) at many communities.
    deals = [(a, b, 8) for a in range(1, 14) for b in range(1, 14) if a != b]
    hist = make_recent_hands(std_winner, deals)
    ruleset.ingest("obsidian", hist)
    # despite the lower-wins prior, learned data says 13 beats 4
    assert ruleset.result("obsidian", 13, 4, 8) == 1.0
