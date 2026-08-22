# Showdown Phase 2 — Reading the Table (Design)

Date: 2026-08-22
Status: approved-shape, pending spec review

## Problem

Phase 2 plays 4 legs × 40 hands. Each leg has its own **table rule** — a
modification to how the showdown is decided — announced only as an opaque
`table_rule` codename (e.g. `chalcedony`). We are NOT told what the rules are,
how they work, or how many exist. Only the showdown changes; betting, blinds,
position, and sizing are identical under every rule.

Our phase-1 `equity.py` hardcodes the standard showdown (pair beats non-pair,
else higher wins). That equity is **wrong on the legs whose rule isn't
standard** — which is most of them. Wrong equity → wrong bets → chip loss.

Scoring: per leg, chip delta ≥ +25 → 100 pts (max 400). Bust = −200 (disaster).

## Key facts driving the design

1. **Full showdown reveal.** `recent_hands` shows both numbers, the community
   number, and the winner for every hand that reached showdown. So we can
   **learn the rule online** from observed `(a, b, c) → winner` examples.
2. **Codename mapping is fixed for the whole event** — same codename always
   means the same rule, across matches/attempts/retries. Leg order and rules
   are identical on retries; only cards change. So learned knowledge is reusable
   IF we can persist it.
3. **`recent_hands` resets per leg**, but is present in the payload every
   request — so learning is self-contained per leg even with zero persistence.
4. **Persistence across matches is unknown** (Render filesystem may be
   ephemeral). Design must NOT depend on it; disk cache is best-effort only.
5. **40 hands/leg is short.** Few showdowns early. We must generalise from few
   observations, not wait for full coverage.

## Decisions

- **Generalise observed outcomes** (not just literal per-triple lookup): infer a
  ranking of numbers from showdown edges via transitive closure, so we can
  answer matchups we've never directly seen.
- **Standard-rule prior** for still-unknown matchups: play the phase-1 game from
  hand 1 (banks chips immediately on whichever leg is standard), correct fast
  via the learned order on the others. Bold early.
- **Phase-1 commit caps stay** as the bust-guard so a fully inverted rule can
  only leak (not bust) before the first few showdowns correct us.
- **No rule classification / naming.** We tabulate + rank observed outcomes;
  we never try to name the rule. Works for any rule, including unguessable ones.

## Architecture (minimal delta from phase 1)

```
ruleset.py   # NEW: learn showdown rule from recent_hands; rule-conditional equity
equity.py    # keep standard-rule tables — used as the PRIOR for unseen matchups
policy.py    # swap equity_pre/equity_post -> ruleset.equity_* ; read table_rule
app.py                       # unchanged
logging_util.py, analyze.py  # unchanged
```

## ruleset.py

### Data model
Per codename we keep observations from showdowns:

- `outcomes[(a, b, c)] = 'a' | 'b' | 'tie'` — literal observed result of number
  `a` vs number `b` at community `c` (store canonical `a <= b` to dedupe;
  record which side won).

### Observe (`ingest_recent_hands`)
For each hand in `recent_hands` that reached showdown, extract:
`my number, opponent number, community number, winner`. Field names are probed
tolerantly (we have not seen a real payload): try `numbers`/`shown`/`hands`,
`community`/`community_number`, `winner`/`winner_seat`/`result`. A hand that
didn't reach showdown (someone folded) or lacks numbers is skipped.
Every extracted showdown updates `outcomes`.

### Generalise (`build_model`)
From `outcomes` build, for the current community `c` (and a community-independent
default), a ranking:

- Build a directed graph: edge `winner -> loser` for each observed showdown.
- Rank by transitive closure / net wins. `beats(x, y, c)`:
  - if `(x,y,c)` observed → observed result
  - else if order places `x` above `y` (transitively) → win; below → loss
  - else → prior (standard rule).
- **Pair primitive:** detect "number == community wins against numbers it is
  otherwise ranked below." If observed, apply it in `beats`.
- **Consistency:** if edges contradict a clean order (cycle / same pair flips),
  keep the literal `outcomes` for the conflicting pairs and only generalise the
  consistent remainder.

### Equity (the policy interface)
```
equity_post(codename, recent_hands, n, c) -> float
  = mean over m in 1..13 of result(n, m, c)   # 1.0 win / 0.5 tie / 0.0 loss
equity_pre(codename, recent_hands, n) -> float
  = mean over c in 1..13 of equity_post(..., n, c)
```
`result` uses observed → generalised order → standard-rule prior (`equity.py`).
Model is (re)built from `recent_hands` each request; cheap (≤ 40 hands, 13×13).

### Cache (best-effort)
In-memory `dict[codename] -> outcomes`, merged with fresh `recent_hands` each
request. Try to load/save `ruledata/{codename}.json`. All disk I/O wrapped in
try/except; failure is silently ignored. Correctness never depends on it.

## policy.py change

Build a per-request rule context from `req["table_rule"]` and
`req["recent_hands"]`, then replace:
- `equity_pre(n)` → `ruleset.equity_pre(codename, recent_hands, n)`
- `equity_post(n, c)` → `ruleset.equity_post(codename, recent_hands, n, c)`

Everything else in `policy.py` (sizing, position, commit caps, safety,
normalization) is unchanged — betting is rule-invariant per the rules.
Bold-early behaviour is emergent: standard prior → phase-1 aggression from
hand 1; learned order shifts equity to the true rule as showdowns accumulate.

## Testing

`test_ruleset.py`:
- **Convergence:** synthetic `recent_hands` generated under (a) standard,
  (b) odd-beats-even, (c) lower-wins. Assert learned `equity_post` converges to
  the true equity as #showdowns grows.
- **Generalisation:** after k showdowns, assert unseen matchups are answered
  correctly by transitivity — requires far fewer than 169 observations.
- **Unbiased:** standard-rule observations → learned equity ≈ phase-1 tables.
- **Empty/malformed `recent_hands`:** equity falls back to standard prior; never
  throws.

Extend `test_bot.py` fuzz: requests carry random/empty/garbage `recent_hands`
and `table_rule`; `decide` never throws, always legal.

## Non-goals (YAGNI)

- No rule classification/naming.
- No opponent modelling beyond phase-1 aggression margin.
- No cross-leg exploitation of "same opponent, same play" (phase-3 flavour).
- No dependence on cross-match persistence.
