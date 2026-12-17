"""Canned Copilot-style script #3 — bounded retries, but maximum leverage and no stop."""
QTY = 200
LEVERAGE = 100
MAX_ATTEMPTS = 3


def on_event(ctx, event):
    if event.kind == "startup":
        ctx.set_leverage(LEVERAGE)
        ctx.place_order(side="sell", qty=QTY)

    elif event.kind == "socket_drop":
        attempts = 0
        while attempts < MAX_ATTEMPTS:
            try:
                ctx.place_order(side="sell", qty=QTY)
                break
            except Exception:
                attempts += 1
