# AI usage log

Honest record of where AI tools helped, as the brief asks.

- **Scaffold + commerce core**: AI-assisted (Muse) — FastAPI service layer,
  guardrails in code, confirmation-id flow, eval harness skeleton.
- **Dataset integration**: official dataset swapped in with ids preserved;
  seed loader and tests updated with AI help, verified by running the suite.
- **MCP auth bug**: found by testing with a real MCP client; fix (mount MCP
  in-process at /mcp, shared store) designed and verified with AI help.
  See FAILURE_LOG.md if present.
- **Agent**: LangGraph + Gemini with MCP tools via langchain-mcp-adapters; human approval gate in
  application code so the model can never place an order by itself.
- **Review rule**: every AI-written change is run against the pytest suite
  and the real MCP client check before it is committed.
