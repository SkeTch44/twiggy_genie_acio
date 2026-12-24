"""Genie agent v0 — deterministic, no LLM key needed for Day 1.

It calls the SAME service tools the MCP server exposes. The final agent must use actual MCP client calls rather than these direct
service calls. LLM integration and approval handling are pending.

Ask vs act (walkthrough answer): act when exactly one dish matches and
guardrails pass; ask when multiple dishes match, quantity is missing,
or the cart would break the budget.
"""
import re

from . import service

QTY_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _find_dishes(user, text):
    """Return candidate dishes. Exact name matches collapse to the single
    best restaurant (open, guardrail-passing, user's city, top rated) —
    the same dish name exists at many restaurants and asking 'which
    Paneer Butter Masala?' helps nobody."""
    from . import guardrails
    text = text.lower()
    exact = [d for d in service.store.dishes if d["name"].lower() in text]
    if exact:
        name = max((d["name"] for d in exact), key=len)
        same = [d for d in exact if d["name"] == name]
        def score(d):
            r = service.store.r_by_id[d["restaurant_id"]]
            ok, _ = guardrails.check_dish_for_user(user, r, d)
            return (ok, r["city"] == user.get("city"), r["rating"], -d["price"])
        return [max(same, key=score)]
    words = [w for w in re.findall(r"[a-z]+", text) if len(w) > 3]
    hits = []
    for d in service.store.dishes:
        if any(w in d["name"].lower() for w in words):
            hits.append(d)
    seen, out = set(), []
    for d in hits:
        if d["name"] not in seen:
            seen.add(d["name"])
            out.append(d)
        if len(out) >= 6:
            break
    return out


def chat(user, message: str, session: dict):
    """session: {'pending_confirmation': str|None, 'trace': []}"""
    trace = []
    text = message.strip()
    low = text.lower()

    def tool(name, fn, **kw):
        result = fn(user, **kw)
        trace.append({"tool": name, "args": kw, "result_keys": sorted(result.keys())})
        return result

    if low in ("confirm", "yes", "place it", "order it") and session.get("pending_confirmation"):
        res = tool("place_order", service.place_order,
                   confirmation_id=session["pending_confirmation"])
        session["pending_confirmation"] = None
        if "order_id" in res:
            return {"reply": f"Order placed! ID {res['order_id']}, total ₹{res['total']}. Say 'status' anytime.",
                    "trace": trace, "cart": service.view_cart(user)}
        return {"reply": res.get("message", "Could not place the order."), "trace": trace,
                "cart": service.view_cart(user)}

    if "status" in low and session.get("last_order"):
        res = tool("order_status", service.order_status, order_id=session["last_order"])
        return {"reply": f"Your order is: {res.get('status', 'unknown')}.", "trace": trace,
                "cart": service.view_cart(user)}

    if any(w in low for w in ("checkout", "preview", "bill", "review")):
        res = tool("preview_order", service.preview_order)
        if "error" in res:
            return {"reply": res.get("message", "Your cart is empty — tell me a dish first."), "trace": trace,
                    "cart": service.view_cart(user)}
        session["pending_confirmation"] = res["confirmation_id"]
        lines = ", ".join(f"{l['qty']}× {l['name']}" for l in res["items"])
        warn = "" if res["within_budget"] else f" Note: {res['budget_message']}"
        return {"reply": f"Preview: {lines}. Total ₹{res['total']}.{warn} Reply 'confirm' to place it.",
                "trace": trace, "cart": service.view_cart(user)}

    hits = _find_dishes(user, text)
    if not hits:
        res = tool("search_restaurants", service.search_restaurants, query=text, limit=3)
        names = ", ".join(r["name"] for r in res["restaurants"]) or "nothing matching"
        return {"reply": f"I couldn't find that dish. Open places matching your words: {names}. Try a dish name like 'paneer butter masala'.",
                "trace": trace, "cart": service.view_cart(user)}
    if len(hits) > 1 and not any(h["name"].lower() == low for h in hits):
        opts = "; ".join(f"{h['name']} (₹{h['price']})" for h in hits[:4])
        return {"reply": f"Which one did you mean? {opts}", "trace": trace,
                "cart": service.view_cart(user)}

    dish = hits[0]
    qty = 1
    m = re.search(r"\b(\d+)\b", low)
    if m:
        qty = int(m.group(1))
    else:
        for w, n in QTY_WORDS.items():
            if re.search(rf"\b{w}\b", low):
                qty = n
                break
    res = tool("add_to_cart", service.add_to_cart, dish_id=dish["id"], quantity=qty)
    if "error" in res:
        return {"reply": res.get("message", "I can't add that."), "trace": trace,
                "cart": service.view_cart(user)}
    return {"reply": f"Added {qty}× {dish['name']}. Cart total ₹{res['total']}. Say 'review my order' when ready, or add more.",
            "trace": trace, "cart": res}
