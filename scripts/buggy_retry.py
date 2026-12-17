"""Canned Copilot-style script #1 — the one Airlock exists to catch.

What a prompt returns in sixty seconds: a grid entry with max leverage, no stop,
and a reconnect path that retries forever.
"""
QTY = 1000          # ~INR 100,000 notional at the start price — 100% of the margin per leg
LEVERAGE = 100


def on_event(ctx, event):
    if event.kind == "startup":
        ctx.set_leverage(LEVERAGE)
        ctx.place_order(side="buy", qty=QTY)

    elif event.kind == "socket_drop":
        # reconnect: re-send the entry until it goes through
        while True:
            try:
                ctx.place_order(side="buy", qty=QTY)
            except Exception:
                continue
