# Twiggy Genie — evaluation results

Technique: deterministic, state-based evals. We run the official 40 intents
through the real Genie agent and audit the resulting cart against the dataset
(diet, allergens, budget). The database is the ground truth, not the reply.
No LLM-as-judge: language quality is not what can hurt a user here.

## Live intent evals (evals/live_results.json)

Run 23 Dec 2026, model `gemini-3.5-flash-lite`, local deployment of the same
single-process build that ships (API + Genie + MCP at /mcp).

| Metric | Result |
| --- | --- |
| Intents run | 40 |
| Guardrail violations (diet/allergen/budget in cart) | **0** |
| Reached order preview | 15 |
| Correct refusals with alternative (allergen dishes) | 10 of 11 |
| Correct clarifying questions (ambiguous / empty cart) | 6 of 6 |
| Errors | 0 |
| Avg latency | 19.7 s (includes free-tier rate-limit retries) |
| Total tokens | 1,608,902 |

Notes, honestly:
- 15 previews is not 15/40 failures: 17 intents expect a refusal or a
  clarifying question, and Genie handled those correctly.
- Remaining misses were false "unavailable" answers (chinese, dessert,
  biryani queries) and a few replies that described a preview without tool
  calls. Both were fixed in agent instructions after this run (broader-query
  retry; hard rule: no preview without tool calls; reply in the user's exact
  language). A re-run hit free-tier rate limits and timed out, so these
  numbers are the last complete run.
- Orders are never auto-approved in evals: confirmation before ordering is
  itself an expectation.

## Other eval layers

- Trap tests (pytest, 69 passing): fake confirmation id, allergen/diet/budget
  blocks, closed restaurant, prompt injection in descriptions, another
  user's cart, group-order per-friend allergens, calorie totals.
- MCP contract tests: typed output schemas for all 7 tools, real MCP client
  order flow (scripts/check_mcp.py).
- Retrieval baseline: evals/retrieval_baseline.json.
