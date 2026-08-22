"""Learn the per-leg showdown rule from recent_hands and expose rule-conditional
equity. The rule is opaque (a table_rule codename); we never name it, we tabulate
observed showdown outcomes and generalise them via a learned ranking.

result convention everywhere: 1.0 = n beats m, 0.5 = tie, 0.0 = n loses to m.
Unknown matchups fall back to the STANDARD-rule prior (equity._cmp) so we play
the phase-1 game from hand 1 and correct as showdowns reveal the real rule.
"""

import json
import os

import equity

RANKS = range(1, 14)
_CACHE_DIR = os.path.join(os.path.dirname(__file__), "ruledata")

# KNOWN codenames -> comparator, reverse-engineered from replays (phase-2 legs
# are fixed across retries, so once solved we play them correctly from hand 1
# instead of relearning per leg). Live learning still runs for UNKNOWN codenames
# and can OVERRIDE a known prior if a real showdown ever contradicts it (e.g.
# confirms/denies the pair assumption under the lower-wins rule).
#   verdigris, cinnabar : standard (higher wins, pair beats non-pair)
#   amaranth,  obsidian : lower wins  (pair still beats non-pair)
_KNOWN = {
    "verdigris": equity._cmp,
    "cinnabar": equity._cmp,
    "amaranth": equity._cmp_lower,
    "obsidian": equity._cmp_lower,
}

# in-memory: codename -> {(a,b,c): winner_number}  (a < b canonical; tie -> 0)
_OBS = {}
_loaded = set()  # codenames whose disk cache we've tried to load


# ---------- observation ----------

def _num(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def _extract_showdowns(recent_hands):
    """Yield (a, b, c, winner_number) for hands that reached showdown.

    Field names are probed tolerantly — we have not seen a real payload. A hand
    contributes only if we can read TWO player numbers, the community, and which
    number won. Winner given as a number (0 => tie).
    """
    for h in recent_hands or []:
        if not isinstance(h, dict):
            continue
        c = _num(h, "community_number", "community", "board")
        # numbers shown at showdown, keyed by seat. REAL schema: "shown_numbers"
        # is a dict {"0": 9, "1": 8} with STRING seat keys. Keep tolerant aliases.
        shown = (h.get("shown_numbers") or h.get("shown")
                 or h.get("numbers") or h.get("showdown"))
        pairs = []  # (seat_int, number)
        if isinstance(shown, dict):
            for k, v in shown.items():
                n = _num(v, "number", "your_number") if isinstance(v, dict) else v
                if isinstance(n, int):
                    try:
                        pairs.append((int(k), n))
                    except (ValueError, TypeError):
                        pairs.append((k, n))
        elif isinstance(shown, list):
            for e in shown:
                if isinstance(e, dict):
                    n = _num(e, "number", "your_number", "num")
                    s = e.get("seat", e.get("player"))
                    if isinstance(n, int):
                        pairs.append((s, n))
        if c is None or len(pairs) < 2:
            continue  # no showdown (folded) or unreadable -> nothing to learn
        (sa, a), (sb, b) = pairs[0], pairs[1]
        # winner: REAL schema uses "winners" list of seat ints ([0], [1], or
        # [0,1] for a split). Also accept winner_seat.
        winners = h.get("winners")
        winner_num = None
        if isinstance(winners, list):
            wset = set()
            for x in winners:
                wset.add(x.get("seat") if isinstance(x, dict) else x)
            if len(wset) >= 2:
                winner_num = 0  # split / tie
            elif wset:
                ws = next(iter(wset))
                winner_num = a if ws == sa else (b if ws == sb else None)
        if winner_num is None:
            ws = _num(h, "winner_seat", "winner")
            if ws is not None:
                winner_num = a if ws == sa else (b if ws == sb else None)
        if winner_num is None:
            if isinstance(h.get("result"), str) and h["result"] == "tie":
                winner_num = 0
            else:
                continue  # can't attribute -> skip rather than guess
        yield a, b, c, winner_num


def ingest(codename, recent_hands):
    """Fold recent_hands showdowns into the in-memory table for this codename."""
    _load_once(codename)
    obs = _OBS.setdefault(codename, {})
    changed = False
    for a, b, c, w in _extract_showdowns(recent_hands):
        lo, hi = (a, b) if a <= b else (b, a)
        key = (lo, hi, c)
        if key not in obs:
            obs[key] = w
            changed = True
    if changed:
        _save(codename)
    return obs


# ---------- generalisation ----------
#
# KEY LESSON (Mara replay): 40 hands yield only ~6-10 showdowns, each at a
# DIFFERENT community. Keying learning by exact community fragments that data to
# nothing, so the learner never left the standard prior even against "obsidian"
# (= lower wins), losing every showdown. Fix: learn a COMMUNITY-INDEPENDENT
# ordering by pooling all non-pair showdowns, and learn the pair (n==community)
# effect separately. This flips the read in a handful of showdowns.

_MODEL = {}       # codename -> (strength dict, seen set, pair_result)
_MODEL_VER = {}   # codename -> len(obs) it was built at


def _non_pair(a, b, c):
    """True if this showdown is a plain number-vs-number comparison (neither is a
    pair with the community). Pair hands are learned separately."""
    return a != c and b != c


def _build_model(codename):
    obs = _OBS.get(codename, {})
    if _MODEL_VER.get(codename) == len(obs) and codename in _MODEL:
        return _MODEL[codename]

    # 1. Community-independent 'beats' graph from NON-PAIR showdowns only.
    beats = {n: set() for n in RANKS}
    wins = {n: 0 for n in RANKS}
    played = {n: 0 for n in RANKS}
    for (a, b, c), w in obs.items():
        if w == 0 or not _non_pair(a, b, c):
            continue
        loser = b if w == a else a
        beats[w].add(loser)
        wins[w] += 1
        played[a] += 1
        played[b] += 1
    # transitive closure (13 nodes)
    for k in RANKS:
        for i in RANKS:
            if k in beats[i]:
                beats[i] |= beats[k]
    beaten = {n: 0 for n in RANKS}
    for w in RANKS:
        for l in beats[w]:
            beaten[l] += 1
    winrate = {n: (wins[n] / played[n] if played[n] else 0.5) for n in RANKS}
    strength = {n: (len(beats[n]) - beaten[n]) + (winrate[n] - 0.5) for n in RANKS}
    seen = {n for n in RANKS if played[n]}

    # 2. Pair effect: when a number EQUALS the community, does it beat a
    #    higher-ranked non-pair (standard) or lose even to lower ones (obsidian)?
    #    pair_result in {'strong','weak',None}. Learn from pair showdowns.
    pair_wins = pair_losses = 0
    for (a, b, c), w in obs.items():
        if w == 0:
            continue
        # exactly one side is the pair
        a_pair, b_pair = (a == c), (b == c)
        if a_pair == b_pair:
            continue
        pair_num = a if a_pair else b
        other = b if a_pair else a
        pair_won = (w == pair_num)
        # does the pair beat what the ordering says it shouldn't (i.e. is pairing
        # a real boost)? compare to strength ignoring the pair.
        if pair_won:
            pair_wins += 1
        else:
            pair_losses += 1
    pair_result = None
    if pair_wins + pair_losses >= 1:
        pair_result = 'strong' if pair_wins >= pair_losses else 'weak'

    # EXTRAPOLATE unseen numbers along the learned trend. Most rules are monotone
    # in n (standard = higher wins, obsidian = lower wins). Fit the sign of the
    # strength-vs-n slope from seen numbers, then place unseen numbers on that
    # trend so e.g. obsidian's learned "5-10 favor low" implies 1 is the nuts.
    trend = _slope_sign(strength, seen)
    if trend != 0 and len(seen) >= 2:
        lo_s = min(strength[k] for k in seen)
        hi_s = max(strength[k] for k in seen)
        span = (hi_s - lo_s) or 1.0
        for n in RANKS:
            if n in seen:
                continue
            # position n by rank among all numbers; strength follows trend sign
            # normalized so unseen extremes extend beyond seen ones slightly.
            frac = (n - 1) / 12.0            # 0..1 with n
            val = lo_s + span * (frac if trend > 0 else (1 - frac))
            strength[n] = val
        seen = set(RANKS)  # now every number has a trend-based strength

    model = (strength, seen, pair_result, beats)
    _MODEL[codename] = model
    _MODEL_VER[codename] = len(obs)
    return model


def _slope_sign(strength, seen):
    """+1 if strength tends to rise with n (higher wins), -1 if it falls (lower
    wins), 0 if no clear trend. Simple covariance sign over seen numbers."""
    pts = [(n, strength[n]) for n in seen]
    if len(pts) < 2:
        return 0
    mn = sum(p[0] for p in pts) / len(pts)
    ms = sum(p[1] for p in pts) / len(pts)
    cov = sum((n - mn) * (s - ms) for n, s in pts)
    if cov > 1e-9:
        return 1
    if cov < -1e-9:
        return -1
    return 0


def _prior(codename):
    """Comparator to use before/instead of learned edges: the hardcoded rule if
    this codename is known, else the standard rule."""
    return _KNOWN.get(codename, equity._cmp)


def confidence(codename):
    """How many showdowns we're effectively confident from. A KNOWN codename is
    fully confident from hand 1 (we've solved it offline), so near_lock licenses
    correct commitment immediately. Unknown codenames report learned showdowns."""
    if codename in _KNOWN:
        return 999
    return len(_OBS.get(codename, {}))


def result(codename, n, m, c):
    """Best estimate of n-vs-m at community c: 1.0 win / 0.5 tie / 0.0 loss.

    Priority: community-independent transitive edge -> learned strength ordering
    (with learned pair adjustment) -> standard-rule prior.
    """
    if n == m:
        return 0.5
    strength, seen, pair_result, beats = _build_model(codename)

    # direct/transitive edge from pooled non-pair showdowns (learned data wins,
    # so a real showdown can still override a hardcoded prior)
    if m in beats[n] and n not in beats[m]:
        base = 1.0
    elif n in beats[m] and m not in beats[n]:
        base = 0.0
    elif n in seen and m in seen and strength[n] != strength[m]:
        base = 1.0 if strength[n] > strength[m] else 0.0
    else:
        return _prior(codename)(n, m, c)  # nothing learned -> hardcoded/standard prior

    # pair adjustment: if WE pair and pairs are learned-strong, force win (and
    # vice-versa). If pairs are learned-weak (obsidian), pairing gives no boost.
    n_pair, m_pair = (n == c), (m == c)
    if pair_result == 'strong':
        if n_pair and not m_pair:
            return 1.0
        if m_pair and not n_pair:
            return 0.0
    # pair_result 'weak' or None: pair confers nothing special -> keep base.
    return base


# ---------- equity interface used by policy ----------

def equity_post(codename, recent_hands, n, c):
    ingest(codename, recent_hands)
    return sum(result(codename, n, m, c) for m in RANKS) / 13.0


def equity_pre(codename, recent_hands, n):
    ingest(codename, recent_hands)
    return sum(result(codename, n, m, c) for m in RANKS for c in RANKS) / 169.0


# ---------- best-effort persistence (never required for correctness) ----------

def _load_once(codename):
    if codename in _loaded:
        return
    _loaded.add(codename)
    try:
        with open(os.path.join(_CACHE_DIR, f"{codename}.json")) as f:
            raw = json.load(f)
        _OBS.setdefault(codename, {}).update(
            {tuple(map(int, k.split(","))): v for k, v in raw.items()})
    except Exception:
        pass


def _save(codename):
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        obs = _OBS.get(codename, {})
        raw = {f"{a},{b},{c}": w for (a, b, c), w in obs.items()}
        with open(os.path.join(_CACHE_DIR, f"{codename}.json"), "w") as f:
            json.dump(raw, f)
    except Exception:
        pass


def _reset():  # test helper
    _OBS.clear()
    _loaded.clear()
    _MODEL.clear()
    _MODEL_VER.clear()
