# Airlock — pre-deployment blast-radius gate for API Copilot scripts

**Delta Exchange × Techfest Hackathon — Round 2 submission**
**One-line pitch:** API Copilot writes the bot. Airlock tries to break it first — then hands it a key sized to the worst loss it just proved the bot could cause.

---

## 1. The problem (from our Round 1 submission)

AlgoHub's API Copilot turns a prompt into working trading code, and the APIs execute
whatever that code asks for. Between the two features sits no check: the only gate is a
human reading Python they may not fully evaluate, at 2 a.m., on a venue with no close and
up to 100× leverage. Liquidation engines and stop-losses all react *after* a position
exists. We found no control anywhere that derives a limit from a script's own worst-case
loss *before* it gets a key.

## 2. The journey the prototype runs (end to end)

1. **Script in.** The trader selects (or pastes) a Copilot-written bot. Airlock's AST
   analyser reads it live: order loops with no attempt cap, maximum leverage without a
   stop, missing `reduce_only`. `eval`/`exec`/dynamic imports are **refused, not guessed**.
   Output: a one-line blast-radius verdict — e.g. *"whole margin — unbounded order loop
   at 100×"*.
2. **Budget in, key out.** The trader sets a loss budget (default ₹5,000 on ₹1,00,000
   capital). An adversary replays the script against **Delta's real last-48 hours of
   BTCUSD 5m candles** (fetched live from Delta's public REST API) under four conservative
   scenarios — including a stress jump sized from the live 95th-percentile adverse move —
   and grid-searches the largest per-order notional whose *worst replay* stays inside the
   budget. Result: a derived cap (typically ≈ ₹4,500 vs the script's requested
   ₹1,01,000) and a certificate SHA-256-bound to the script file. Editing the script
   voids the certificate.
3. **Order gate.** Any order the trader tries meets the policy before Delta does:
   - within the cap → **PASSED**;
   - above the cap → **CLAMPED** (resized so a full retry loop fits the budget);
   - one order whose worst case (notional × live worst-5m move) exceeds the entire
     budget → **BLOCKED**, with the arithmetic shown.
4. **2 a.m. fault.** The same script, the same path, with and without Airlock: every
   order clamped, breaker backstops, budget held (₹290 loss) — versus liquidation and
   ₹51,662 lost (51.7% of capital) with no gate. Every number is produced by replay,
   nothing is typed.
5. **Morning brief.** The enforcement audit (JSONL, sim clock) shows each check: clamps,
   fills, the breaker trip.

**Live Delta API:** the trader pastes their own API key (held in server memory only,
never written to disk). Balances and open orders load from Delta; a gate-approved order
is placed on the real BTCUSD perpetual as a limit order **always 50% away from the mark**
so it cannot fill during judging, then cancelled from the UI. Nothing trades with real
funds.

## 3. Where the AI is (and where it isn't)

**In:** static analysis (AST → findings → verdict); the replay adversary that searches
worst-case loss over live-candle-derived scenarios; the calibration layer that computes
the proxy's conservative per-notional estimate (worst adverse 5m move × 3, inflated) from
the last 576 live candles. Decisions and explanations come out live — change the budget,
the script or the market data and every number changes.

**Out (deliberately):** the breaker is a deterministic rule, the O(1) order-path counters
are arithmetic, and the certificate check is a hash. Nothing in the safety path is a
model guess — the same stance we stated in Round 1.

## 4. How to run

```bash
pip install -r requirements.txt
uvicorn airlock.server:app --host 0.0.0.0 --port 8000
# open http://localhost:8000/
python3 -m pytest tests/ -q        # 15 tests: analyser, policy invariants, API/offline, e2e budget hold
```

Dependencies: `fastapi`, `uvicorn`, `pytest` (stdlib elsewhere). No build step, no
database, no queue — a judge can open the page and use it immediately. Offline mode
("Market data → Offline") keeps the full journey working without network.

## 5. Architecture (fits Delta's APIs, nothing heavy)

```
dashboard.html  ──REST──►  FastAPI server
                            ├─ analyser (AST)  ├─ adversary (replay, grid search)
                            ├─ certificate (SHA-256)  ├─ proxy (O(1) counters + breaker)
                            ├─ Delta client (public candles/tickers; signed private
                            │   requests: HMAC-SHA256(method+ts+path+query+body))
                            └─ audit log (JSONL)
```

Production shape (stated, not built): the proxy becomes a pre-trade check at Delta's
order gateway fed by the certificate's policy — O(1) counters, no new infrastructure.
The prototype uses an in-process enforcement layer so the behaviour is demonstrable.

## 6. The case for Delta (scored criterion, with the prototype's own numbers)

- **More orders / volume:** every certified script is an API key that would otherwise
  stay in the sandbox. The gate converts "don't deploy" into a bounded "deploy": the
  demo's script moves from a blocked ₹1,01,000-per-order retry storm to a certified
  ₹4,563 cap — real flow, sized to a proved loss.
- **Copilot conversion:** API Copilot's honest non-developer user currently has two
  choices — don't go live, or gamble. Airlock is the third option. Every conversion is
  an API user who otherwise stays in demo mode.
- **Retention & support:** "your bot blew up my account" becomes a timestamped audit
  entry and a certificate — fewer disputes, fewer tickets.
- **Defensible risk posture:** for a venue with high retail leverage and AI-generated
  order flow, "keys are scoped to a proved worst case" is a position Delta can show a
  regulator. FIU-grade narrative, no new infrastructure.
- **Cost:** O(1) counters on the hot path; certification runs off-session on public
  market data. Nothing Delta has to build first.

## 7. Honesty notes (we state these before a judge asks)

- Replay is conservative by construction: inflated spreads, guaranteed stress jumps,
  policy = worst across scenarios; caps are enforced independently of the simulator.
- Live orders are safety-priced 50% from mark — placed and cancelled, never filled.
- Round 1's illustrative figures (0.4%, eight seconds) are *not* claimed here; every
  number on this page comes from the running system.
- Limitations: `eval`/`exec` refused; cross-margin portfolio effects out of scope;
  simulator fidelity is the binding risk (mitigated by inflation + live calibration).
