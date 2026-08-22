# Showdown Phase 1 Bot — Build Spec

Build a heads-up betting bot for the "Showdown" game (rules summarized below). Python 3.11+, Flask, single process, no database. Optimize for correctness and iteration speed, not scale. One request in flight at a time.

## Game rules (condensed, authoritative)

- Heads-up, 100 hands, both start with 200 chips. Blinds 1/2, alternating via a button.
- Each player dealt one secret integer uniform on 1–13, independent. One community integer uniform on 1–13 revealed between two betting rounds (`pre_reveal`, `post_reveal`).
- Showdown: player number == community number is a **pair**; any pair beats any non-pair. Otherwise higher number wins. Equal results split pot.
- No-limit betting. `bet`/`raise` `amount` = **total for that round**, must lie in `[min_raise_to, max_raise_to]` (server-provided, already stack-adjusted).
- Server POSTs full game state to `/move` on our turn; respond within 5s with `{"action": ..., "amount": ...}` (`amount` only for bet/raise). `legal_actions` in the request is authoritative — only ever reply with one of those.
- Illegal/late responses become check-or-fold; 5 in a row forfeits. Never rely on retries; handler must be side-effect-free and fast.
- Goal: finish chip delta ≥ +10. Busting (stack 0) = −200 flat. Asymmetric: avoiding one disaster matters more than maximizing winrate.

## Architecture

Three modules, plus app entry:

```
app.py          # Flask routes: POST /move, GET /health
equity.py       # exact equity computation (pure functions)
policy.py       # decision logic (pure function: request dict -> action dict)
logging_util.py # JSONL logging of every request+response
```

`policy.decide(req: dict) -> dict` is the only entry point the route calls. Pure function, no globals mutated, fully unit-testable.

## equity.py

Exact enumeration, no simulation.

```python
def equity_pre(n: int) -> float:
    # enumerate 13x13 (opponent m, community c), wins + 0.5*ties, /169
    # pair beats non-pair; both pair -> compare impossible here except m==n==c (tie);
    # neither pairs -> higher wins; equal -> tie

def equity_post(n: int, c: int) -> float:
    # enumerate opponent m in 1..13, /13
    # if n == c: lose to nothing, tie iff m == c
    # else: lose iff m == c or m > n; tie iff m == n
```

Precompute both as lookup tables at import time. Include asserts as sanity tests:
- `equity_pre(7) == 0.5` exactly (closed form: `(18.5 + 11*(n-1))/169`)
- `equity_post(c, c) == 12.5/13` for all c
- `equity_post(13, 5) == 11.5/13`

## policy.py

All tunable constants in a CONFIG dict at top of file. Values below are v1 defaults — expect to tune after replay analysis.

### Shared inputs derived per request
- `E` = raw equity (pre or post table).
- `price` = `to_call / (pot + to_call)` when `to_call > 0`.
- `aggression` = count of opponent `bet`/`raise` entries in `current_hand_actions` this hand.
- `bet_frac` = `to_call / pot` (how large is the bet relative to pot before matching).
- `commit_frac` = chips we'd have committed this hand after calling, as fraction of `starting_stack`.

### Range adjustment (crude v1)
Raw equity assumes opponent uniform. Penalize when they've shown aggression:

```
required_equity = price + margin
margin = 0.03
       + 0.05 * (aggression >= 2)          # raised earlier AND betting again
       + 0.05 * (bet_frac > 1.0)           # overbet
       + 0.07 * (commit_frac > 0.35)       # big commitment demands near-nuts
```

### Post-reveal decisions (in priority order)
1. **Pair (`n == c`)**: max value. If `to_call > 0`: raise to `min(max_raise_to, ~3x their bet total)`. Else bet `round(0.75 * pot)` clamped to `[min_raise_to, max_raise_to]`. Never fold a pair.
2. **Unpaired 12–13**: bet `0.6 * pot` if unopened; call any bet where `E > required_equity`; raise only vs small bets (`bet_frac < 0.5`).
3. **Everything else**: check when free. Facing a bet: call iff `E > required_equity` AND `commit_frac <= 0.35`; otherwise fold. Never raise.
4. **No bluffs in v1.** Placeholder branch with a `BLUFF_FREQ = 0.0` constant for later.

### Pre-reveal decisions
- `E >= 0.70` (n >= 10): raise to `4 * big_blind` if unraised; vs a raise, call while `commit_frac <= 0.15`, else fold unless n == 13.
- `0.45 <= E < 0.70` (n in 6..9): call/check when price <= 0.20; fold to larger.
- `E < 0.45` (n <= 5): check when free; fold to any bet beyond the blind completion if price > 0.10.
- Cap: never commit more than 15% of starting stack pre-reveal without n >= 12.

### Safety invariants (enforce last, before returning)
- Chosen action must be in `legal_actions`; else fall back: `check` if legal, else `call` if `to_call <= 2`, else `fold`.
- `amount` clamped into `[min_raise_to, max_raise_to]`; if clamping breaks intent (e.g. min raise forces > 35% commit without pair/12+), downgrade raise -> call.
- If anything raises an exception, return `check`/`fold` fallback. Wrap `decide` in try/except at the route level.

## app.py

- `POST /move`: parse JSON, call `policy.decide`, log request+response as one JSONL line, return JSON. Target < 50ms compute.
- `GET /health`: return 200 `"ok"`.
- Run with `flask run` / `app.run(port=5000)`. Deployment is localhost + `ngrok http 5000` (ngrok run in a separate terminal so Flask restarts keep the URL).

## logging_util.py

Append one JSON line per /move call to `logs/{match_id}.jsonl`: full request + our response + computed `E`, `price`, `margin`. This is the tuning feedback loop.

Also write a standalone script `analyze.py`:
- Input: a match JSON downloaded from `/matches/<runId>?download=1` (contains every player's actual dealt numbers).
- Output: per-hand table of our number, community, opponent's number, actions, pot result; summary of chips won/lost grouped by (our-hand-strength bucket, action taken); list of the 5 biggest losing pots.
- Purpose: identify where chips leaked and whether the opponent bot's bet sizes correlate with its numbers (exploit detection for v2).

## Tests

`pytest` file covering:
- equity table sanity (the asserts above, plus monotonicity in n).
- policy on ~10 hand-written request fixtures: pair always aggressive, junk folds to overbet, pot-odds call at good price, amount always within bounds, action always in `legal_actions`, blind-completion calls pre-reveal at price <= 0.10.
- fuzz: 1000 randomized request dicts (random legal_actions subsets, random stacks/pots) -> response is always legal, never throws.

## Non-goals for v1

- No opponent modeling beyond the aggression margin.
- No bluffing.
- No state across requests (ignore `recent_hands` for decisions; it is logged for analysis only).
- No async, no gunicorn, no Docker.
