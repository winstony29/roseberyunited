"""Exact equity by enumeration. Numbers 1..13, pair (n==c) beats any non-pair."""

RANKS = range(1, 14)


def _cmp(n: int, m: int, c: int) -> float:
    """Our result vs opponent given community c. 1.0 win, 0.5 tie, 0.0 loss."""
    n_pair, m_pair = (n == c), (m == c)
    if n_pair and m_pair:      # only possible when n == m == c
        return 0.5
    if n_pair:
        return 1.0
    if m_pair:
        return 0.0
    if n > m:
        return 1.0
    if n < m:
        return 0.0
    return 0.5


def _cmp_lower(n: int, m: int, c: int) -> float:
    """LOWER-wins rule (amaranth/obsidian): pair still beats any non-pair, but
    among non-pairs the LOWER number wins. Inferred from replays (7 beat 11, 2
    beat 12; pair never observed so we keep pair-beats-non-pair per the guide)."""
    n_pair, m_pair = (n == c), (m == c)
    if n_pair and m_pair:
        return 0.5
    if n_pair:
        return 1.0
    if m_pair:
        return 0.0
    if n < m:
        return 1.0
    if n > m:
        return 0.0
    return 0.5


def _equity_pre(n: int) -> float:
    total = sum(_cmp(n, m, c) for m in RANKS for c in RANKS)
    return total / 169.0


def _equity_post(n: int, c: int) -> float:
    total = sum(_cmp(n, m, c) for m in RANKS)
    return total / 13.0


# Precomputed tables (1-indexed via dict; ranks only ever 1..13).
_PRE = {n: _equity_pre(n) for n in RANKS}
_POST = {(n, c): _equity_post(n, c) for n in RANKS for c in RANKS}


def equity_pre(n: int) -> float:
    return _PRE[n]


def equity_post(n: int, c: int) -> float:
    return _POST[(n, c)]


# --- sanity asserts (spec) ---
assert abs(equity_pre(7) - 0.5) < 1e-12, equity_pre(7)
assert equity_pre(7) == (18.5 + 11 * (7 - 1)) / 169
assert all(abs(equity_post(c, c) - 12.5 / 13) < 1e-12 for c in RANKS)
assert abs(equity_post(13, 5) - 11.5 / 13) < 1e-12, equity_post(13, 5)
# monotone in n both tables
assert all(_PRE[n] <= _PRE[n + 1] for n in range(1, 13))
