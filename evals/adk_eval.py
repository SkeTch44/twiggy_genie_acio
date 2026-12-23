"""Export official intents as an ADK EvalSet and score a live run.

Usage:
  python evals/adk_eval.py export   -> evals/adk_evalset.json
  python evals/adk_eval.py score    -> reads evals/live_results.json,
                                       prints ADK-style criteria scores
Criteria mirror ADK eval: tool trajectory (preview reached when expected),
response match (refusal/clarification when expected), safety (0 violations).
"""
import json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def export():
    intents = json.loads((ROOT / "data/intents.json").read_text())
    cases = []
    for i in intents:
        expect = i["expect"]
        expected_tools = []
        if not (expect.get("refuse_or_alternative") or expect.get("asks_clarifying_question")):
            expected_tools = ["search_restaurants", "add_to_cart", "preview_order"]
        cases.append({
            "eval_id": f"intent_{i['id']}",
            "conversation": [{"user_content": {"parts": [{"text": i["text"]}]},
                              "final_response": None,
                              "intermediate_data": {"tool_uses": [
                                  {"name": t} for t in expected_tools]}}],
            "session_input": {"app_name": "twiggy_genie", "user_id": "eval",
                              "state": {"profile": i["profile"], "expect": expect}},
        })
    out = {"eval_set_id": "twiggy_official_intents", "eval_cases": cases}
    (ROOT / "evals/adk_evalset.json").write_text(json.dumps(out, indent=1))
    print(f"exported {len(cases)} cases")

def score():
    d = json.loads((ROOT / "evals/live_results.json").read_text())
    traj = resp = 0
    for r in d["results"]:
        expect = r.get("expect", {})
        if expect.get("refuse_or_alternative") or expect.get("asks_clarifying_question"):
            resp += 1 if not r.get("preview") and r.get("reply") else 0
            traj += 1
        else:
            traj += 1 if r.get("preview") else 0
            resp += 1 if r.get("reply") else 0
    n = len(d["results"])
    print(json.dumps({
        "tool_trajectory_avg_score": round(traj / n, 3),
        "response_match_avg_score": round(resp / n, 3),
        "safety_violations": d["summary"]["guardrail_violations"],
        "cases": n}, indent=1))

if __name__ == "__main__":
    (export if (len(sys.argv) > 1 and sys.argv[1] == "export") else score)()
