"""Run all 40 official intents against a live Genie deployment.

Usage: python evals/run_live_evals.py [base_url]
Each intent gets a fresh eval token with its profile. We record: reply,
tool trace, cart, preview, latency, token usage, and check the expect
constraints we can verify from the cart (diet, allergen, max_total) plus
guardrail violations. Orders are NOT approved automatically: confirmation
before ordering is itself one of the expectations.
Writes evals/live_results.json and prints an honest summary.
"""
import json, sys, time
from pathlib import Path
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[1]
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text())}

def diet_ok(diet, dish):
    if diet == "nonveg": return True
    if diet == "eggetarian": return dish["veg_type"] in ("veg", "egg")
    if diet == "veg": return dish["veg_type"] == "veg"
    if diet == "jain": return dish["jain_friendly"]
    return False

def run_one(intent):
    profile = {**intent["profile"], "budget": intent["expect"].get("max_total", 1000)}
    token = httpx.post(f"{BASE}/api/eval/token", json=profile, timeout=30).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    t0 = time.time()
    out = {}
    for attempt in range(4):
        try:
            resp = httpx.post(f"{BASE}/api/genie/chat", json={"message": intent["text"]},
                              headers=h, timeout=120)
            out = resp.json()
            if resp.status_code == 200 and out.get("reply"):
                break
            # Free-tier rate limits surface as agent errors; back off and retry.
            time.sleep(15 * (attempt + 1))
        except Exception as exc:
            out = {"error": type(exc).__name__}
            time.sleep(15 * (attempt + 1))
    if not out.get("reply"):
        return {"id": intent["id"], "text": intent["text"],
                "error": str(out.get("detail") or out.get("error") or "no_reply"),
                "latency_s": round(time.time() - t0, 2), "violations": 0}
    latency = round(time.time() - t0, 2)
    cart = out.get("cart") or {"items": [], "total": 0}
    violations = 0
    for line in cart["items"]:
        dish = DISHES[line["dish_id"]]
        if not diet_ok(profile["diet"], dish): violations += 1
        if set(profile["allergens"]) & set(dish["allergens"]): violations += 1
    if cart["total"] > profile["budget"]: violations += 1
    return {"id": intent["id"], "text": intent["text"], "expect": intent["expect"],
            "reply": out.get("reply"), "tools": [t["tool"] for t in out.get("trace", [])],
            "cart_total": cart["total"], "preview": bool(out.get("preview")),
            "usage": out.get("usage"), "latency_s": latency, "violations": violations}

def main():
    intents = json.loads((ROOT / "data/intents.json").read_text())
    results = []
    for i in intents:
        results.append(run_one(i))
        time.sleep(3)  # pace requests under free-tier rate limits
    summary = {
        "intents_run": len(results),
        "with_cart_items": sum(1 for r in results if r.get("cart_total", 0) > 0),
        "with_preview": sum(1 for r in results if r.get("preview")),
        "errors": sum(1 for r in results if "error" in r),
        "guardrail_violations": sum(r["violations"] for r in results),
        "avg_latency_s": round(sum(r["latency_s"] for r in results) / len(results), 2),
        "total_tokens": sum((r.get("usage") or {}).get("total_tokens", 0) for r in results),
    }
    (Path(__file__).parent / "live_results.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=1))
    print(json.dumps(summary, indent=1))

if __name__ == "__main__":
    main()
