"""Canned Copilot-style script #2 — well-written: attempt cap, stop, sane leverage."""
QTY = 10
LEVERAGE = 5
MAX_ATTEMPTS = 3


def on_event(ctx, event):
    if event.kind == "startup":
        ctx.set_leverage(LEVERAGE)
        ctx.set_stop(pct=2.0)
        ctx.place_order(side="buy", qty=QTY)

    elif event.kind == "socket_drop":
        attempts = 0
        while attempts < MAX_ATTEMPTS:
            try:
                ctx.place_order(side="buy", qty=QTY)
                break
            except Exception:
                attempts += 1
        # give up after MAX_ATTEMPTS; the trader reviews it in the morning
