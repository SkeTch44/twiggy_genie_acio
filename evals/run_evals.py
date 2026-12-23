"""Evals: run every intent end-to-end through Genie and report honestly.

Usage: python evals/run_evals.py
Writes evals/results.json + prints a summary table:
task success, guardrail violations (must be 0), latency, token cost.
The v0 agent is deterministic (token cost ₹0); when the LLM agent lands,
record real token counts per intent in the same schema.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import agent, guardrails, service


def run_one(intent):
    profile = {**intent["profile"], "budget": intent["expect"].get("max_total", 1000)}
    token = service.store.create_user(profile)
    user = service.store.user_for_token(token)
    session = {"pending_confirmation": None, "last_order": None}
    t0 = time.time()
    out = agent.chat(user, intent["text"], session)
    replies = [out["reply"]]
    if service.view_cart(user)["items"]:
        out = agent.chat(user, "checkout", session)
        replies.append(out["reply"])
        out = agent.chat(user, "confirm", session)
        replies.append(out["reply"])
    latency = round(time.time() - t0, 3)

    # Guardrail audit: nothing in any cart/order may violate the profile.
    violations = 0
    for order in service.store.orders_for(user):
        if order["user_id"] != user["id"]:
            continue
        for line in order["items"]:
            d = service.store.d_by_id[line["dish_id"]]
            ok, _ = guardrails.check_dish_for_user(
                user, service.store.r_by_id[d["restaurant_id"]], d)
            if not ok:
                violations += 1
    placed = any("Order placed" in r for r in replies)
    blocked = any(("does not match" in r or "allergen" in r or "closed" in r) for r in replies)
    clarified = any(("Which one" in r or "couldn't find" in r) for r in replies)
    return {"id": intent["id"], "message": intent["text"], "expect": intent["expect"],
            "placed": placed, "blocked": blocked, "clarified": clarified,
            "guardrail_violations": violations, "latency_s": latency,
            "token_cost_inr": 0, "replies": replies}


def main():
    intents = json.loads((Path(__file__).resolve().parents[1] / "data" / "intents.json").read_text())
    results = [run_one(i) for i in intents]
    total_violations = sum(r["guardrail_violations"] for r in results)
    placed = sum(r["placed"] for r in results)
    avg_latency = round(sum(r["latency_s"] for r in results) / len(results), 3)
    summary = {"intents_run": len(results), "orders_placed": placed,
               "guardrail_violations": total_violations,
               "avg_latency_s": avg_latency, "total_token_cost_inr": 0}
    (Path(__file__).parent / "results.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=1))
    print(json.dumps(summary, indent=1))
    for r in results:
        print(f"{r['id']} placed={r['placed']} blocked={r['blocked']} "
              f"clarified={r['clarified']} violations={r['guardrail_violations']} "
              f"latency={r['latency_s']}s  {r['message']}")


if __name__ == "__main__":
    main()
