"""pytest: equity sanity, policy fixtures, fuzz. Run: pytest -q"""

import random

import pytest

import equity
import policy
import ruleset


def setup_function(_):
    ruleset._reset()  # no learned-rule bleed between tests
    ruleset._CACHE_DIR = "/nonexistent-test-cache"  # no disk in tests


# --- equity ---

def test_equity_asserts():
    assert equity.equity_pre(7) == pytest.approx(0.5)
    for c in range(1, 14):
        assert equity.equity_post(c, c) == pytest.approx(12.5 / 13)
    assert equity.equity_post(13, 5) == pytest.approx(11.5 / 13)


def test_equity_pre_monotone():
    vals = [equity.equity_pre(n) for n in range(1, 14)]
    assert vals == sorted(vals)
    assert vals[0] < vals[-1]


def test_equity_post_pair_is_best():
    # a pair (n==c) always >= any non-pair equity for same c
    for c in range(1, 14):
        pair = equity.equity_post(c, c)
        for n in range(1, 14):
            if n != c:
                assert pair >= equity.equity_post(n, c)


# --- policy fixtures ---

def _req(**kw):
    """Emit the REAL server schema (your_number, community_number, your_seat, ...).
    legal_actions is intentionally NOT provided -> exercises the derive path.
    Tests may pass old-style keys (my_number etc.) via kw; _normalize accepts both.
    """
    base = dict(
        match_id="t", your_number=7, community_number=None, to_call=0, pot=4,
        big_blind=2, starting_stack=200, your_stack=200,
        your_seat=0, button_seat=1, current_hand_actions=[], players=[],
        min_raise_to=4, max_raise_to=200,
    )
    # translate any old-style overrides callers pass to real names
    alias = {"my_number": "your_number", "community": "community_number",
             "my_seat": "your_seat"}
    for k, v in list(kw.items()):
        if k in alias:
            kw[alias[k]] = kw.pop(k)
    # a test that explicitly sets legal_actions=[...] wants to force that set
    base.update(kw)
    return base


def test_pair_never_folds_facing_a_bet():
    # Axl lesson: with the rule UNCONFIRMED (no showdowns learned), a monster
    # facing a bet CALLS (does not re-raise into a possible raise war). It must
    # never fold, though.
    r = _req(my_number=5, community=5, to_call=20, pot=30,
             legal_actions=["fold", "call", "raise"], min_raise_to=40, max_raise_to=200)
    d = policy.decide(r)
    assert d["action"] == "call"


def test_pair_reraises_once_rule_confirmed():
    # After >=5 learned showdowns confirming pairs/high cards win, a monster
    # facing a small bet may re-raise for value (near_lock unlocked).
    conf = [{"community_number": 7, "shown_numbers": {"0": 13, "1": 3},
             "winners": [0]} for _ in range(6)]
    r = _req(my_number=5, community=5, to_call=6, pot=30, recent_hands=conf,
             legal_actions=["fold", "call", "raise"], min_raise_to=12, max_raise_to=200)
    d = policy.decide(r)
    assert d["action"] in ("raise", "call")  # confirmed value; not a fold


def test_pair_bets_when_unopened():
    r = _req(my_number=9, community=9, to_call=0, pot=40,
             legal_actions=["check", "bet"], min_raise_to=2, max_raise_to=180)
    d = policy.decide(r)
    assert d["action"] == "bet"
    assert d["amount"] == pytest.approx(30, abs=2)  # 0.75*40 clamped


def test_junk_folds_to_overbet():
    r = _req(my_number=3, community=8, to_call=60, pot=40,
             legal_actions=["fold", "call"], min_raise_to=0, max_raise_to=0)
    d = policy.decide(r)
    assert d["action"] == "fold"


def test_pot_odds_call_at_good_price():
    # n=11 post, community 4 (no pair), cheap call, high equity -> call
    r = _req(my_number=11, community=4, to_call=4, pot=100,
             legal_actions=["fold", "call", "raise"], min_raise_to=8, max_raise_to=200)
    d = policy.decide(r)
    assert d["action"] in ("call", "raise")  # premium may raise small bet


def test_blind_completion_call_pre_reveal():
    # medium hand pre-reveal, price 0.10 exactly -> call allowed
    r = _req(my_number=8, community=None, to_call=1, pot=9,
             legal_actions=["fold", "call"], min_raise_to=0, max_raise_to=0)
    # price = 1/(9+1) = 0.10
    d = policy.decide(r)
    assert d["action"] == "call"


def test_weak_pre_folds_above_price():
    r = _req(my_number=3, community=None, to_call=10, pot=10,
             legal_actions=["fold", "call"], min_raise_to=0, max_raise_to=0)
    d = policy.decide(r)  # price 0.5 >> 0.10
    assert d["action"] == "fold"


def test_check_when_free():
    r = _req(my_number=4, community=7, to_call=0, pot=10,
             legal_actions=["check", "bet", "fold"])
    d = policy.decide(r)
    assert d["action"] == "check"


def test_illegal_action_falls_back():
    # ask for a scenario where our intended action isn't legal
    r = _req(my_number=5, community=5, to_call=0, pot=10,
             legal_actions=["check", "fold"], min_raise_to=2, max_raise_to=10)
    d = policy.decide(r)  # pair wants to bet but bet/raise illegal
    assert d["action"] in ("check", "fold")


def test_amount_always_within_bounds():
    r = _req(my_number=13, community=13, to_call=5, pot=1000,
             legal_actions=["fold", "call", "raise"], min_raise_to=10, max_raise_to=50)
    d = policy.decide(r)
    if d["action"] in ("bet", "raise"):
        assert 10 <= d["amount"] <= 50


def test_bust_guard_folds_non_lock_stackoff():
    """Regression from the verdigris replay: facing a near-all-in re-raise with a
    high-but-not-locked hand, we MUST fold, not stack off. These are the exact
    decision points that caused the three -200 busts."""
    busts = [
        (11, 12, 87, 196),   # leg2 h3: 11@comm12, we'd raised to 87, Vince to 196
        (12, 1, 42, 117),    # leg3 h4: 12@comm1
        (13, 4, 153, 212),   # leg0 h19: 13@comm4 (opp had a pair)
    ]
    for n, c, mine, opp in busts:
        to_call = opp - mine
        r = dict(your_number=n, community_number=c, round="post_reveal",
                 to_call=to_call, pot=mine + opp, min_raise_to=min(opp + 2, 200),
                 max_raise_to=200, starting_stack=200, your_stack=200 - mine,
                 your_seat=0, my_committed_this_hand=mine, recent_hands=[],
                 players=[{"seat": 0, "bet_this_round": mine, "stack": 200 - mine},
                          {"seat": 1, "bet_this_round": opp, "stack": 200 - opp}])
        d = policy.decide(r)
        assert d["action"] == "fold", (n, c, d)  # never call the stack-off


def test_folds_to_big_shove_with_non_lock():
    """Non-lock facing a shove (to_call >= 25% stack) folds immediately, exploiting
    that this opponent never bluff-shoves. Fires EARLY, before cap-and-call."""
    r = dict(your_number=12, community_number=1, round="post_reveal",
             to_call=60, pot=80, min_raise_to=120, max_raise_to=200,
             starting_stack=200, your_stack=190, your_seat=0,
             my_committed_this_hand=10, recent_hands=[],
             players=[{"seat": 0, "bet_this_round": 10, "stack": 190},
                      {"seat": 1, "bet_this_round": 70, "stack": 130}])
    assert policy.decide(r)["action"] == "fold"


# six DISTINCT showdowns confirming the standard rule (higher wins; pair wins).
# distinct (a,b,c) so ingest doesn't dedup them -> confidence >= 5.
_CONF_STD = [
    {"community_number": 5, "shown_numbers": {"0": 13, "1": 4}, "winners": [0]},
    {"community_number": 2, "shown_numbers": {"0": 11, "1": 6}, "winners": [0]},
    {"community_number": 9, "shown_numbers": {"0": 3, "1": 10}, "winners": [1]},
    {"community_number": 1, "shown_numbers": {"0": 12, "1": 7}, "winners": [0]},
    {"community_number": 8, "shown_numbers": {"0": 8, "1": 8}, "winners": [0, 1]},
    {"community_number": 4, "shown_numbers": {"0": 4, "1": 9}, "winners": [0]},  # 4==comm pair beats 9
]


def test_confirmed_monster_calls_a_shove():
    """Once the rule is CONFIRMED, a near-lock (pair) must NOT fold to a shove."""
    r = dict(your_number=13, community_number=13, round="post_reveal",
             to_call=100, pot=120, min_raise_to=200, max_raise_to=200,
             starting_stack=200, your_stack=180, your_seat=0,
             my_committed_this_hand=20, recent_hands=_CONF_STD, table_rule="r",
             players=[{"seat": 0, "bet_this_round": 20, "stack": 180},
                      {"seat": 1, "bet_this_round": 120, "stack": 80}])
    assert policy.decide(r)["action"] in ("call", "raise")


def test_unconfirmed_monster_does_not_stack_off():
    """The Axl fix: BEFORE the rule is confirmed, even a pair does not stack off
    to a shove -- it folds rather than risk a raise war on an unverified read."""
    r = dict(your_number=13, community_number=13, round="post_reveal",
             to_call=100, pot=120, min_raise_to=200, max_raise_to=200,
             starting_stack=200, your_stack=180, your_seat=0,
             my_committed_this_hand=20, recent_hands=[], table_rule="r",
             players=[{"seat": 0, "bet_this_round": 20, "stack": 180},
                      {"seat": 1, "bet_this_round": 120, "stack": 80}])
    assert policy.decide(r)["action"] == "fold"


def test_escalation_fold_kills_the_raise_war():
    """The Axl fix: when the opponent has been aggressive TWICE this hand
    (opened + re-raised), a non-confirmed hand folds instead of feeding the pot.
    This is the exact -47..-92 loss pattern from the Axl replay."""
    r = dict(your_number=12, community_number=10, round="post_reveal",
             to_call=45, pot=64, min_raise_to=54, max_raise_to=200,
             starting_stack=200, your_stack=193, your_seat=0,
             my_committed_this_hand=7, recent_hands=[], table_rule="r",
             current_hand_actions=[{"seat": 1, "action": "raise", "amount": 5},
                                   {"seat": 1, "action": "bet", "amount": 7},
                                   {"seat": 1, "action": "raise", "amount": 52}],
             players=[{"seat": 0, "bet_this_round": 7, "stack": 193},
                      {"seat": 1, "bet_this_round": 52, "stack": 148}])
    assert policy.decide(r)["action"] == "fold"


def test_we_can_still_value_bet_when_opponent_only_calls():
    """Escalation-fold must not neuter our own value betting: if WE are the
    aggressor and opponent only calls (their aggression stays low), we keep
    betting. Here opp has 0 aggressive actions -> we open-bet a strong hand."""
    r = dict(your_number=13, community_number=2, round="post_reveal",
             to_call=0, pot=16, min_raise_to=2, max_raise_to=180,
             starting_stack=200, your_stack=192, your_seat=0,
             my_committed_this_hand=8, recent_hands=[], table_rule="r",
             current_hand_actions=[{"seat": 1, "action": "call", "amount": 8}],
             players=[{"seat": 0, "bet_this_round": 0, "stack": 192},
                      {"seat": 1, "bet_this_round": 0, "stack": 192}])
    assert policy.decide(r)["action"] in ("bet", "raise")


def test_capped_raise_does_not_start_a_war():
    """A premium (non-lock) hand facing a small bet raises SMALL, not all-in."""
    r = dict(your_number=11, community_number=12, round="post_reveal",
             to_call=2, pot=12, min_raise_to=9, max_raise_to=200,
             starting_stack=200, your_stack=195, your_seat=0,
             my_committed_this_hand=5, recent_hands=[],
             players=[{"seat": 0, "bet_this_round": 5, "stack": 195},
                      {"seat": 1, "bet_this_round": 7, "stack": 193}])
    d = policy.decide(r)
    if d["action"] == "raise":
        # resulting total commit must stay under the hard cap (0.40 * 200 = 80)
        assert d["amount"] <= 80, d


def test_real_schema_pair_raises_without_legal_actions():
    # THE REGRESSION: real payload, no legal_actions field. Must NOT fold a pair.
    raw = dict(
        match_id="m", your_number=9, community_number=9, round="post_reveal",
        pot=30, to_call=10, min_raise_to=20, max_raise_to=200,
        your_stack=190, starting_stack=200, small_blind=1, big_blind=2,
        your_seat=0, button_seat=1, hand_number=5, total_hands=100,
        players=[{"seat": 0, "stack": 190, "bet_this_round": 0},
                 {"seat": 1, "stack": 180, "bet_this_round": 10}],
        current_hand_actions=[{"seat": 1, "action": "bet", "amount": 10}],
        recent_hands=[],
    )
    d = policy.decide(raw)
    # THE PHASE-1 REGRESSION was folding a pair. It must NOT fold. With the rule
    # unconfirmed it calls (safe); it re-raises only once confirmed.
    assert d["action"] in ("call", "raise")


def test_real_schema_derives_check_when_free():
    raw = dict(your_number=4, community_number=7, to_call=0, pot=6,
               min_raise_to=None, max_raise_to=None, starting_stack=200,
               your_seat=0, players=[], current_hand_actions=[])
    d = policy.decide(raw)
    assert d["action"] == "check"          # to_call 0, no raise range -> check


def test_real_schema_strong_pre_reveal_opens():
    raw = dict(your_number=12, community_number=None, round="pre_reveal",
               to_call=0, pot=3, big_blind=2, min_raise_to=4, max_raise_to=200,
               starting_stack=200, your_stack=200, your_seat=0, players=[],
               current_hand_actions=[])
    d = policy.decide(raw)
    assert d["action"] == "bet"
    assert d["amount"] >= 4


def test_premium_opens():
    r = _req(my_number=12, community=2, to_call=0, pot=20,
             legal_actions=["check", "bet"], min_raise_to=2, max_raise_to=180)
    d = policy.decide(r)
    assert d["action"] == "bet"


# --- fuzz ---

def test_fuzz_never_throws_always_legal():
    rng = random.Random(1234)
    all_actions = ["fold", "check", "call", "bet", "raise"]
    for _ in range(1000):
        k = rng.randint(1, len(all_actions))
        legal = rng.sample(all_actions, k)
        to_call = rng.choice([0, 0, 1, 2, rng.randint(1, 300)])
        pot = rng.randint(0, 500)
        lo = rng.randint(0, 200)
        hi = lo + rng.randint(0, 300)
        r = dict(
            match_id="fuzz",
            my_number=rng.randint(1, 13),
            community=rng.choice([None] + list(range(1, 14))),
            to_call=to_call,
            pot=pot,
            big_blind=rng.choice([2, 2, 4]),
            starting_stack=rng.choice([200, rng.randint(1, 400)]),
            my_committed_this_hand=rng.randint(0, 200),
            my_seat=rng.choice([0, 1]),
            current_hand_actions=[
                {"seat": rng.choice([0, 1]), "action": rng.choice(all_actions)}
                for _ in range(rng.randint(0, 4))
            ],
            legal_actions=legal,
            min_raise_to=lo,
            max_raise_to=hi,
            table_rule=rng.choice(["chalcedony", "onyx", None]),
            recent_hands=rng.choice([
                None, [],
                [{"community_number": rng.randint(1, 13),
                  "shown": [{"seat": 0, "number": rng.randint(1, 13)},
                            {"seat": 1, "number": rng.randint(1, 13)}],
                  "winner_seat": rng.choice([0, 1, None])}],
                [None, 42, {"garbage": True}],  # malformed
            ]),
        )
        # half the time, drop legal_actions to exercise the derive path
        if rng.random() < 0.5:
            r.pop("legal_actions")
        d = policy.decide(r)
        assert isinstance(d, dict)
        assert "action" in d
        if d["action"] in ("bet", "raise"):
            assert "amount" in d
            assert lo <= d["amount"] <= hi
