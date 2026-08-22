"""Decision logic. Pure: request dict -> {"action","amount"?}. Never throws to caller."""

import ruleset


def _E_pre(req, n):
    return ruleset.equity_pre(req.get("table_rule"), req.get("recent_hands"), n)


def _E_post(req, n, c):
    return ruleset.equity_post(req.get("table_rule"), req.get("recent_hands"), n, c)

CONFIG = {
    "margin_base": 0.03,
    "margin_aggr2": 0.05,       # opponent aggression >= 2
    "margin_overbet": 0.05,     # bet_frac > 1.0
    "margin_bigcommit": 0.07,   # commit_frac > 0.35
    "commit_cap": 0.35,         # post-reveal max commit for a marginal call
    "commit_cap_hard": 0.40,    # HARD bust-guard: never exceed w/o near-lock (E>=monster & low aggr)
    "shove_frac": 0.25,         # to_call >= this*stack == opponent shoving; non-lock folds (never-bluff read)
    "confident_showdowns": 5,   # need >= this many learned showdowns before trusting a "near-lock" enough to stack off
    "pre_commit_cap": 0.15,     # pre-reveal max commit without n>=12
    "pair_raise_mult": 3.0,     # raise-to = 3x their bet total
    "pair_bet_frac": 0.75,      # bet = 0.75 pot when unopened
    "premium_bet_frac": 0.60,   # 12-13 open bet
    "pre_open_bb_mult": 4.0,    # pre-reveal open raise to 4bb
    "pre_call_price": 0.20,     # medium hands call up to this price
    "pre_weak_price": 0.10,     # weak hands fold above this price
    "monster_eq": 0.90,         # >= this learned equity => nuts (was: pair). Pair=0.9615 under std prior
    "premium_eq": 0.75,         # >= this => premium (was: unpaired 12-13)
    "BLUFF_FREQ": 0.0,          # placeholder, no bluffs in v1
}


def decide(raw: dict) -> dict:
    try:
        req = _normalize(raw)
        return _validate(_decide(req), req)
    except Exception:
        return _fallback(_normalize(raw))


def _normalize(raw: dict) -> dict:
    """Map the real server schema to the internal names the policy uses, and
    DERIVE legal_actions (the server does not send it). Legality:
      - to_call == 0 -> check is legal; bet legal iff raise range present
      - to_call  > 0 -> fold + call legal; raise legal iff raise range present
    fold is always offered when facing a bet; check only when free.
    """
    r = dict(raw)  # shallow copy; never mutate caller's dict
    # field aliases (accept either the real name or the old spec name)
    r["my_number"] = raw.get("your_number", raw.get("my_number"))
    r["community"] = raw.get("community_number", raw.get("community"))
    r["my_seat"] = raw.get("your_seat", raw.get("my_seat"))
    r["my_stack"] = raw.get("your_stack", raw.get("my_stack"))
    to_call = raw.get("to_call", 0) or 0
    lo = raw.get("min_raise_to")
    hi = raw.get("max_raise_to")
    can_raise = lo is not None and hi is not None and hi >= lo

    if "legal_actions" not in raw or not raw.get("legal_actions"):
        la = []
        if to_call > 0:
            la += ["fold", "call"]
        else:
            la.append("check")
        if can_raise:
            la.append("raise" if to_call > 0 else "bet")
        r["legal_actions"] = la

    # chips we've already put in THIS hand (for commit_frac). Prefer our own
    # bet_this_round from players[]; else sum our bet/raise deltas is unavailable
    # pre-normalization, so 0 is a safe floor.
    r["my_committed_this_hand"] = _my_committed(raw)
    return r


def _my_committed(raw: dict) -> int:
    seat = raw.get("your_seat", raw.get("my_seat"))
    for p in raw.get("players", []) or []:
        if p.get("seat") == seat:
            return p.get("bet_this_round", 0) or 0
    return raw.get("my_committed_this_hand", 0) or 0


def diagnostics(raw: dict) -> dict:
    """E, price, margin for logging. Best-effort; never throws."""
    try:
        req = _normalize(raw)
        n = req["my_number"]
        c = req.get("community")
        to_call = req.get("to_call", 0) or 0
        pot = req.get("pot", 0) or 0
        start = req.get("starting_stack", 200) or 200
        price = to_call / (pot + to_call) if to_call > 0 else 0.0
        bet_frac = to_call / pot if pot > 0 else 0.0
        committed = (req.get("my_committed_this_hand", 0) or 0) + to_call
        commit_frac = committed / start if start > 0 else 1.0
        E = _E_post(req, n, c) if c is not None else _E_pre(req, n)
        margin = _required_equity(price, _opp_aggression(req), bet_frac, commit_frac) - price
        return {"E": round(E, 4), "price": round(price, 4), "margin": round(margin, 4)}
    except Exception:
        return {}


def _validate(d: dict, req: dict) -> dict:
    """Last-line safety: action must be legal; amount clamped into bounds."""
    legal = req.get("legal_actions", []) or []
    act = d.get("action")
    if act not in legal:
        return _fallback(req)
    if act in ("bet", "raise"):
        lo, hi = req.get("min_raise_to"), req.get("max_raise_to")
        if lo is None or hi is None or hi < lo:
            return _fallback(req)
        d = {"action": act, "amount": int(round(_clamp(d.get("amount", lo), lo, hi)))}
    else:
        d = {"action": act}  # strip stray amount
    return d


# --- helpers ---

def _fallback(req: dict) -> dict:
    legal = req.get("legal_actions", []) or []
    if "check" in legal:
        return {"action": "check"}
    if "call" in legal and (req.get("to_call", 0) or 0) <= 2:
        return {"action": "call"}
    if "fold" in legal:
        return {"action": "fold"}
    # nothing sane available; check/call/fold all illegal shouldn't happen
    return {"action": legal[0]} if legal else {"action": "fold"}


def _opp_aggression(req: dict) -> int:
    me = req.get("my_seat")
    n = 0
    for a in req.get("current_hand_actions", []) or []:
        if a.get("action") not in ("bet", "raise"):
            continue
        actor = a.get("seat", a.get("player_seat", a.get("player")))
        if actor != me:  # unknown actor (None) counts as opponent -> conservative
            n += 1
    return n


def _required_equity(price, aggression, bet_frac, commit_frac):
    c = CONFIG
    m = c["margin_base"]
    if aggression >= 2:
        m += c["margin_aggr2"]
    if bet_frac > 1.0:
        m += c["margin_overbet"]
    if commit_frac > 0.35:
        m += c["margin_bigcommit"]
    return price + m


def _clamp(amount, lo, hi):
    return max(lo, min(hi, amount))


def _raise_to(amount, req):
    """Build a legal bet/raise dict, clamped. Returns (dict, actual_amount)."""
    lo = req["min_raise_to"]
    hi = req["max_raise_to"]
    amt = int(round(_clamp(amount, lo, hi)))
    act = "raise" if "raise" in req.get("legal_actions", []) else "bet"
    return {"action": act, "amount": amt}, amt


def _can_raise(req):
    la = req.get("legal_actions", [])
    return ("raise" in la or "bet" in la) and req.get("min_raise_to") is not None \
        and req.get("max_raise_to") is not None and req["max_raise_to"] >= req["min_raise_to"]


def _check_or_call(req, want_call):
    la = req.get("legal_actions", [])
    if want_call and "call" in la:
        return {"action": "call"}
    if "check" in la:
        return {"action": "check"}
    if "call" in la and (req.get("to_call", 0) or 0) == 0:
        return {"action": "call"}
    return {"action": "fold"} if "fold" in la else _fallback(req)


# --- core ---

def _decide(req: dict) -> dict:
    n = req["my_number"]
    c = req.get("community")
    to_call = req.get("to_call", 0) or 0
    pot = req.get("pot", 0) or 0
    bb = req.get("big_blind", 2) or 2
    start = req.get("starting_stack", 200) or 200

    price = to_call / (pot + to_call) if to_call > 0 else 0.0
    bet_frac = to_call / pot if pot > 0 else 0.0
    aggression = _opp_aggression(req)
    # chips already in this hand from us + what we'd add by calling
    my_committed = req.get("my_committed_this_hand", 0) or 0
    commit_frac = (my_committed + to_call) / start if start > 0 else 1.0

    if c is not None:
        E = _E_post(req, n, c)
        return _post_reveal(req, n, c, E, to_call, pot, price, bet_frac,
                            aggression, commit_frac)
    E = _E_pre(req, n)
    return _pre_reveal(req, n, E, to_call, bb, price, commit_frac)


def _post_reveal(req, n, c, E, to_call, pot, price, bet_frac, aggression, commit_frac):
    req_eq = _required_equity(price, aggression, bet_frac, commit_frac)

    # Strength is EQUITY-DRIVEN, not hardcoded on n==c / n>=12. Under the
    # standard prior a pair reads E~=0.96 and 12/13 read high, so phase-1
    # behaviour is preserved; under a learned non-standard rule the genuinely
    # strong hands (whatever they are) get the value treatment. ponytail:
    # thresholds are tuning knobs, revisit after replay.
    monster = E >= CONFIG["monster_eq"]     # was: the pair branch (never fold)
    premium = E >= CONFIG["premium_eq"]     # was: unpaired 12-13

    # near_lock is what LICENSES big commitment. The Axl replay showed the danger:
    # under the standard PRIOR a 12/13 reads as monster, so the bot stacked off on
    # unconfirmed reads and lost every raise war (opponent only escalates when
    # ahead). So a near-lock now requires (a) monster equity, (b) the rule is
    # LEARNED-confirmed (enough showdowns), and (c) opponent not already raising.
    hard = CONFIG["commit_cap_hard"]
    confident = ruleset.confidence(req.get("table_rule")) >= CONFIG["confident_showdowns"]
    near_lock = monster and confident and aggression < 2

    # DON'T START / EXTEND RAISE WARS. Every -47..-92 disaster was us re-raising
    # into a player who only re-raises with the winner. So: if the opponent has
    # already put in a bet/raise this hand, we NEVER re-raise -- we call (within
    # caps) or fold. We only raise when opening an unbet pot.
    opp_has_bet = aggression >= 1 or to_call > 0

    # ESCALATION FOLD: if the opponent has been aggressive TWICE this hand (opened
    # then re-raised), they are not bluffing -- a non-near-lock folds now, before
    # feeding the pot. This is what kills the -52/-87 leaks the chip caps missed.
    if aggression >= 2 and not near_lock:
        return _fold_or_check(req)

    start = req.get("starting_stack", 200) or 200
    shove = to_call >= CONFIG["shove_frac"] * start
    if shove and not near_lock:
        return _fold_or_check(req)

    over_hard = commit_frac > hard
    if over_hard and not near_lock:
        return _fold_or_check(req)

    # 1. Monster.
    if monster:
        if to_call == 0 and not opp_has_bet and _can_raise(req):
            d = _capped_raise(req, CONFIG["pair_bet_frac"] * pot, near_lock)
            return d
        if to_call > 0:
            # facing a bet: only re-raise if we're a CONFIRMED near-lock; else
            # just call within caps. This stops the escalation ladder cold.
            if near_lock and _can_raise(req):
                d = _capped_raise(req, CONFIG["pair_raise_mult"] * to_call, near_lock)
                return d
            if commit_frac <= hard or near_lock:
                return _check_or_call(req, want_call=True)
            return _fold_or_check(req)
        return _check_or_call(req, want_call=True)

    # 2. Premium: value bet when opening, but NEVER re-raise and never stack off.
    if premium:
        if to_call == 0 and not opp_has_bet:
            if _can_raise(req):
                d = _capped_raise(req, CONFIG["premium_bet_frac"] * pot, near_lock)
                return d
            return _check_or_call(req, want_call=False)
        # facing a bet: call only within the hard cap, never re-raise.
        if E > req_eq and commit_frac <= hard:
            return _check_or_call(req, want_call=True)
        return _fold_or_check(req)

    # 3. Everything else: no raise ever.
    if to_call == 0:
        return _check_or_call(req, want_call=False)
    if E > req_eq and commit_frac <= CONFIG["commit_cap"]:
        return _check_or_call(req, want_call=True)
    return _fold_or_check(req)


def _capped_raise(req, target, near_lock):
    """Raise toward `target`, but unless we hold a near-lock, cap the raise-to so
    our resulting commitment stays <= commit_cap_hard of starting stack."""
    if not near_lock:
        start = req.get("starting_stack", 200) or 200
        prior = req.get("my_committed_this_hand", 0) or 0
        ceiling = prior + CONFIG["commit_cap_hard"] * start  # max total chips this hand
        target = min(target, ceiling)
        lo = req.get("min_raise_to")
        # if even the minimum legal raise blows the cap, don't raise -> just call/check
        if lo is not None and lo > ceiling:
            return _check_or_call(req, want_call=True)
    d, _ = _raise_to(target, req)
    return d


def _pre_reveal(req, n, E, to_call, bb, price, commit_frac):
    # Cap: never over-commit pre-reveal unless equity is premium-grade.
    # (equity-driven: "premium" replaces the phase-1 n>=12 hardcode.)
    hard_cap = commit_frac > CONFIG["pre_commit_cap"] and E < CONFIG["premium_eq"]

    if E >= 0.70:
        if to_call == 0 and _can_raise(req) and not hard_cap:
            d, _ = _raise_to(CONFIG["pre_open_bb_mult"] * bb, req)
            return d
        # facing a raise: call while within cap, or when equity is top-tier
        if commit_frac <= CONFIG["pre_commit_cap"] or E >= CONFIG["monster_eq"]:
            return _check_or_call(req, want_call=True)
        return _fold_or_check(req)

    if E >= 0.45:  # n in 6..9
        if to_call == 0:
            return _check_or_call(req, want_call=False)
        if price <= CONFIG["pre_call_price"] and not hard_cap:
            return _check_or_call(req, want_call=True)
        return _fold_or_check(req)

    # E < 0.45 (n <= 5)
    if to_call == 0:
        return _check_or_call(req, want_call=False)
    if price <= CONFIG["pre_weak_price"] and not hard_cap:
        return _check_or_call(req, want_call=True)
    return _fold_or_check(req)


def _fold_or_check(req):
    """Prefer folding when facing a bet, but never fold if checking is free."""
    la = req.get("legal_actions", [])
    if (req.get("to_call", 0) or 0) == 0 and "check" in la:
        return {"action": "check"}
    if "fold" in la:
        return {"action": "fold"}
    return _fallback(req)
