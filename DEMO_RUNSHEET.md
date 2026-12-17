# Airlock — demo runsheet (7 min live + 3 min Q&A)

Judges may take the keyboard. Everything below works with inputs other than our script —
that is the point. **Bold** = you speak it.

## Before you walk in (today, 17 Dec)

1. **Create the API key NOW:** delta.exchange → AlgoHub → Manage API Keys →
   *Trading + Read Data*. **Whitelist the venue's public IPv4** (keys are India-IP only;
   grab it from the error message if wrong, or `curl ifconfig.me`). Key creation blocks
   for 30 min after 5 wrong OTPs — do not rush it.
2. Push the repo to GitHub (README = `SUBMISSION_README.md`, rename to `README.md`).
3. Get the public app link: run locally + cloudflared (below), or any host with Python.
   Test the link on **phone hotspot** as well as venue Wi-Fi.
4. Open the app, connect the key once, confirm balances load, place + cancel one
   safety order. Then disconnect (fresh start for judges).

```bash
# on your laptop, in the repo:
pip install -r requirements.txt
uvicorn airlock.server:app --host 0.0.0.0 --port 8000
# second terminal — public link judges can open:
cloudflared tunnel --protocol http2 --url http://localhost:8000
# -> https://random-words.trycloudflare.com  (paste as the submission link)
```

## The 7 minutes (18 Dec) — walk the journey on the running app

| Time | Screen | Say |
|---|---|---|
| 0:00–0:30 | Header: live BTCUSD price + sparkline, Δ-worst chip | "This is Delta's live market data — the price you see, and the calibration chip means every number below is computed from Delta's last 576 five-minute candles, refreshed live." |
| 0:30–1:30 | **1 Script** → Analyze | "A trader pastes a Copilot bot. Airlock reads it: retry storm, line 17; 100× with no stop. Verdict before any key exists: whole margin." *(judge may pick another preset or paste their own — it re-analyzes)* |
| 1:30–2:30 | **2 Certify** → change budget, Certify | "She sets a ₹5,000 loss budget. The adversary replays this script against real candles — 88×4 scenarios — and derives the cap: ₹4,563 instead of the ₹1,01,000 the script asked for. Worst replay stays inside budget. Certificate hash-bound; edit the script, it voids." *(change the budget yourself — cap moves)* |
| 2:30–3:30 | **3 Gate** → type an order, Check | "Now an order tries to go through: ₹50,000 → clamped to ₹4,561, with the arithmetic. Try a huge one → blocked: one order can lose more than the whole budget." |
| 3:30–4:30 | **3 Gate** → Connect key → Send | "Connecting our Delta key — balances come from the real API. Send: the gate approves, Delta receives a real limit order 50% from the mark so it cannot fill, we cancel it live." *(if key fails: "read-only key at this IP, the send path is one flag away" — move on, do not stall)* |
| 4:30–5:45 | **4 Fault** → Run WITH / WITHOUT | "2 a.m., socket drops, same script, same path: with Airlock ₹290 — budget held, breaker at order 27. Without: ₹51,662, liquidated — 51.7% of capital gone. Every number is replay output." |
| 5:45–6:15 | **5 Audit** | "The morning brief: every clamp, fill and breaker trip, timestamped. This is what support and compliance see instead of a dispute." |
| 6:15–7:00 | **6 Value for Delta** | "For Delta: certified keys = order flow that stays in the sandbox today; Copilot conversion; audit trail instead of tickets; O(1) counters — ships on what already exists. Nothing heavy to build first." |

**Finish line:** *"No API key without a proved loss limit. Try changing anything — it all
recomputes."*

## The 3 minutes of Q&A — first answers

**"Isn't this just a rate limit / position cap?"**
> Caps without a loss number are guesses. A 5-order script at 100× with no stop passes
> every hand-set rate limit and still loses the margin on a 1% move. Airlock derives the
> cap from the trader's budget, replayed against real market data — and we say plainly
> that the breaker at the end is a deterministic rule.

**"How do you know your replay matches Delta?"**
> It doesn't have to match; it has to be conservative. Inflated spreads, guaranteed
> stress jumps sized from the live 95th percentile, policy = worst across scenarios,
> caps enforced independently of the simulator. And the calibration itself comes from
> Delta's own candles, refreshed every certification.

**"What happens when the script is obfuscated / uses eval?"**
> We refuse to certify it. Refusing beats guessing — the key is simply not issued. That
> failure mode is in the certificate's untested-classes list.

**"Will this slow the order path?"**
> Production is O(1) in-memory counters fed by the certificate — sub-millisecond. The
> proxy in this prototype exists so the behaviour is visible; the real home for the
> check is Delta's order gateway, which is how we'd ship it.

**"What did the AI actually decide today?"**
> Three things, live: the AST findings and verdict, the worst-case search that produced
> the cap from your budget and today's candles, and the conservative estimate the
> breaker uses. Everything else is arithmetic we refuse to hide behind a model.

**"Judge changes the script to a clean bot — what happens?"**
> Zero findings, no false positive, still certifies (worst replay ≈ ₹6). The false-
> positive control is part of the demo, not a claim.

## Contingencies

| Failure | Move |
|---|---|
| Venue Wi-Fi dead | Market chip shows "offline fallback"; full journey still works (deterministic path). Say it: "offline mode is the same code path with synthetic data." |
| API key/IP rejected | Skip the live-send beat; the gate, certifier and fault sim need no key. Mention read-only key + IP whitelist as the fix. |
| Public link down | Judges can open `http://<your-laptop-ip>:8000` on the same Wi-Fi — bind `0.0.0.0` (already the default). |
| Slow certify | It takes ~0.1–1.5 s; the spinner is honest. Offline mode is faster — flip the toggle. |
| Judge edits the textarea to garbage | Analyze returns "refused — does not parse". That is a feature; say so. |

## Submission checklist (today)

- [ ] Live web app link (cloudflared/public URL) — judges open it cold, no login
- [ ] Code repository link (GitHub, `SUBMISSION_README.md` as README.md)
- [ ] 2-page README = `SUBMISSION_README.md`
- [ ] API key created + venue IP whitelisted + tested once
- [ ] Repo pushed, app run once from a clean clone on your laptop
