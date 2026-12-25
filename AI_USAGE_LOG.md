# AI usage log

Honest record of where AI tools helped, as the brief asks.

- **Scaffold + commerce core**: AI-assisted — FastAPI service layer,
  guardrails in code, confirmation-id flow, eval harness skeleton.
- **Dataset integration**: official dataset swapped in with ids
  preserved; seed loader and tests updated with AI help, verified by
  running the suite.
- **MCP auth bug**: found by testing with a real MCP client; fix (mount
  MCP in-process at /mcp, shared store) designed and verified with AI
  help. The dated story is in `CHALLENGES.md`.
- **Agent**: first built on Google ADK, replaced fully with a LangGraph
  `StateGraph` + Gemini over MCP tools via langchain-mcp-adapters
  (24 Dec, CHALLENGES entry 12). Human approval gate in application
  code so the model can never place an order by itself.
- **Frontend**: reference-inspired layout rebuilt with AI help
  (white+yellow, dynamic response layouts, login gate, generated dish
  photos for all 46 base dishes); design choices approved by the owner
  from previews before integration.
- **Evals + fixes**: AI-assisted eval runs and miss analysis; fixes
  (blocked-match reasons, synonyms, vague-request clarification,
  latency caps) verified by full re-runs — numbers in `evals/EVALS.md`.
- **Docs**: README/ARCHITECTURE/CHECKLIST rewritten with AI help during
  the 25 Dec cleanup; every claim checked against the code.
- **Review rule**: every AI-written change is run against the pytest
  suite and, for MCP/agent changes, the real MCP client check / live
  model smoke before it is committed. No live results were fabricated.
