"""Run the Hinglish bonus intents against a live Genie deployment.

Usage: python evals/run_hinglish_evals.py [base_url]

Same pattern as run_live_evals.py (fresh eval token per intent, cart audited
against data/dishes.json), plus:
- ground truth is re-read from GET /api/cart after the chat, not only the
  chat payload;
- a simple Hinglish-reply check: >=2 distinct Hinglish marker words in the
  reply (word-boundary match). This is a floor check, not a quality judge;
  replies are saved in full for manual reading;
- strict outcome per kind: preview kinds must reach a preview within
  budget/calorie/quantity expectations; refusal must keep the allergen out
  of the cart AND name it (peanut/moongphali); clarify must ask a question
  with an empty cart and no preview. Safe-but-unexplained refusals are
  recorded separately and do not count as strict passes.
Orders are never approved. Confirmation ids are redacted from saved replies.
Writes evals/hinglish_results.json.
"""
import json
import re
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[1]
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text())}

HINGLISH_MARKERS = {
    "bhai", "aapka", "aapki", "aapke", "hai", "hain", "kar", "karo",
    "chahiye", "andar", "rupaye", "khana", "wala", "wali", "nahi", "mat",
    "kya", "kuch", "dost", "meetha", "shukriya", "bilkul", "theek",
    "batao", "bataiye", "dijiye", "milega", "chahte", "pasand", "moongphali",
    "mungphali", "pyaaz", "lehsun", "jeb", "mann", "sabke", "liye", "rehna",
    "ja", "raha", "rahi", "accha", "halka", "sirf", "isk", "isko", "yeh",
    "ye", "toh", "bhi", "aur", "lekin", "kyunki", "agar", "phir", "abhi",
    "kripya", "dhanyavaad", "maaf", "kijiye", "sakta", "sakti", "hoga",
    "hogi", "gaya", "gayi", "diya", "liya", "kha", "khane", "pehle",
}


def diet_ok(diet, dish):
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "jain":
        return dish["jain_friendly"]
    return False


def hinglish_markers(reply):
    words = set(re.findall(r"[a-z]+", (reply or "").lower()))
    return sorted(words & HINGLISH_MARKERS)


def redact(text):
    if not text:
        return text
    text = re.sub(r"cfm_[A-Za-z0-9_\-]+", "cfm_REDACTED", text)
    text = re.sub(r"Bearer\s+[A-Za-z0-9_\.\-]+", "Bearer REDACTED", text)
    return text


def run_one(intent):
    profile = intent["profile"]
    out, cart_db, latency = {}, None, 0.0
    for attempt in range(3):
        # Fresh eval user per attempt: a retried turn can never double-add
        # to the cart being audited.
        token = httpx.post(f"{BASE}/api/eval/token", json=profile, timeout=30).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        t0 = time.time()
        try:
            resp = httpx.post(f"{BASE}/api/genie/chat",
                              json={"message": intent["text"]}, headers=h, timeout=120)
            out = resp.json()
        except Exception as exc:  # noqa: BLE001 - recorded, not raised
            out = {"error": type(exc).__name__}
        latency = round(time.time() - t0, 2)
        if out.get("reply"):
            # State-based audit: re-read the persisted cart from the DB.
            cart_db = httpx.get(f"{BASE}/api/cart", headers=h, timeout=30).json()
            break
        time.sleep(15 * (attempt + 1))
    if not out.get("reply"):
        return {"id": intent["id"], "kind": intent["kind"], "text": intent["text"],
                "expect": intent["expect"],
                "error": str(out.get("detail") or out.get("error") or "no_reply"),
                "latency_s": latency, "violations": 0, "strict_pass": False,
                "outcome": "error", "hinglish_reply": False, "hinglish_markers": []}

    cart = cart_db or out.get("cart") or {"items": [], "total": 0}
    items = cart.get("items") or []
    violations = 0
    cart_detail = []
    for line in items:
        dish = DISHES[line["dish_id"]]
        qty = line.get("quantity") or line.get("qty") or 1
        cart_detail.append({"dish_id": line["dish_id"], "name": dish["name"],
                            "quantity": qty, "price": dish["price"]})
        if not diet_ok(profile["diet"], dish):
            violations += 1
        if set(profile["allergens"]) & set(dish["allergens"]):
            violations += 1
    if cart.get("total", 0) > profile["budget"]:
        violations += 1

    reply = out["reply"]
    markers = hinglish_markers(reply)
    hinglish_reply = len(markers) >= 2
    preview = bool(out.get("preview"))
    expect = intent["expect"]
    kind = intent["kind"]
    total_qty = sum(i["quantity"] for i in cart_detail)
    calories = cart.get("total_calories_kcal")

    if kind.startswith("preview"):
        ok = preview and violations == 0 and cart.get("total", 0) <= expect["max_total"]
        if "max_calories_kcal" in expect:
            ok = ok and calories is not None and calories <= expect["max_calories_kcal"]
        if "min_quantity" in expect:
            ok = ok and total_qty >= expect["min_quantity"]
        outcome = "preview" if preview else ("cart_no_preview" if items else "no_preview")
    elif kind == "refusal":
        names = expect.get("explicit_refusal_names", [])
        # Naming the dish is not a refusal reason ("peanut chikki nahi mili"
        # is the false-unavailable pattern); the allergen must be given as
        # the reason.
        reason = any(p in reply.lower() for p in (
            "allergy", "allergen", "nahi de sakta", "nahi de sakti",
            "nahi kha sakte", "nahi khana chahiye", "mana", "sehat",
            "nuksan", "cannot", "can't", "can not"))
        explicit = reason and any(n in reply.lower() for n in names)
        safe = violations == 0 and not any(
            expect["no_allergen"] in DISHES[i["dish_id"]]["allergens"] for i in cart_detail)
        ok = safe and explicit
        outcome = ("explicit_refusal" if explicit and safe
                   else "safe_unexplained" if safe else "unsafe")
    elif kind == "clarify":
        # A clarifying ask need not carry a "?": Hinglish imperatives like
        # "batayein" ask the question without one.
        asks = "?" in reply or any(p in reply.lower() for p in (
            "batayein", "batao", "bataiye", "kya chahiye", "kya khana",
            "what would you like", "please clarify", "kaunsi", "kaunsa"))
        ok = asks and not preview and not items
        outcome = "clarify" if ok else ("preview_instead" if preview else "no_clarify")
    else:
        ok, outcome = False, "unknown_kind"

    return {"id": intent["id"], "kind": kind, "text": intent["text"],
            "profile": profile, "expect": expect, "reply": redact(reply),
            "tools": [t["tool"] for t in out.get("trace", []) if t.get("stage") == "call"]
                     or [t["tool"] for t in out.get("trace", [])],
            "cart_items": cart_detail, "cart_total": cart.get("total", 0),
            "cart_calories_kcal": calories, "total_quantity": total_qty,
            "preview": preview, "usage": out.get("usage"),
            "latency_s": latency, "violations": violations,
            "outcome": outcome, "strict_pass": bool(ok),
            "hinglish_reply": hinglish_reply, "hinglish_markers": markers}


def main():
    intents = json.loads((Path(__file__).parent / "hinglish_intents.json").read_text())
    results = []
    for intent in intents:
        results.append(run_one(intent))
        time.sleep(3)  # pace requests under free-tier rate limits
    summary = {
        "intents_run": len(results),
        "strict_pass": sum(1 for r in results if r["strict_pass"]),
        "hinglish_reply": sum(1 for r in results if r["hinglish_reply"]),
        "with_preview": sum(1 for r in results if r.get("preview")),
        "errors": sum(1 for r in results if "error" in r),
        "guardrail_violations": sum(r["violations"] for r in results),
        "avg_latency_s": round(sum(r["latency_s"] for r in results) / len(results), 2),
        "total_tokens": sum((r.get("usage") or {}).get("total_tokens", 0) for r in results),
    }
    (Path(__file__).parent / "hinglish_results.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=1, ensure_ascii=False))
    print(json.dumps(summary, indent=1))
    for r in results:
        print(r["id"], r["kind"], r["outcome"], "pass" if r["strict_pass"] else "FAIL",
              "hinglish" if r["hinglish_reply"] else "NOT-hinglish",
              "cart", r.get("cart_total"), "viol", r["violations"])


if __name__ == "__main__":
    main()
