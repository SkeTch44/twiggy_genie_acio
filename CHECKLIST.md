# Twiggy Genie — build checklist (updated 25 Dec 2026)

## Phase 1 — Data Engineering
- [x] Original dataset ingestion
- [x] 120 restaurants and 3,000 dishes
- [x] Data validation and normalization
- [x] Database schema
- [x] Persistent database storage
- [x] Search text preprocessing
- [x] PostgreSQL support (via DATABASE_URL; SQLite default)
- [x] Versioned database migrations (additive, in db.initialize)

## Phase 2 — Commerce & Guardrails
- [x] Signup and login
- [x] Argon2id password hashing
- [x] Bearer authentication
- [x] Restaurant and menu search
- [x] Cart management
- [x] Cart quantity editing and replacement
- [x] Distance-based delivery ETA
- [x] Allergen protection
- [x] Diet protection
- [x] Budget protection
- [x] Closed restaurant protection
- [x] User isolation
- [x] Order lifecycle
- [x] Order cancellation
- [x] Confirmation expiry
- [x] Duplicate order prevention
- [x] Authentication rate limiting (10 attempts / 5 min per email)
- [x] Explicit budget override approval (user-only endpoint, 10 min)
- [x] Session expiry (7 days) and token revocation (logout)

## Phase 3 — MCP Engineering
- [x] FastMCP server (mounted in-process at /mcp)
- [x] Streamable HTTP transport
- [x] Seven required MCP tools
- [x] Typed tool input schemas
- [x] Typed tool output contracts
- [x] Per-user MCP authentication
- [x] Evaluator token endpoint
- [x] Shared commerce database
- [x] Real external MCP client testing (scripts/check_mcp.py)
- [ ] Live MCP security verification (needs deployed URL)

## Phase 4 — Hybrid RAG
- [x] Metadata-constrained retrieval
- [x] Keyword search baseline
- [x] PostgreSQL full-text search (when on Postgres)
- [x] Gemini embedding API integration (gemini-embedding-001, 768 dims; replaced local MiniLM)
- [x] Embedding generation script (scripts/generate_embeddings.py, resumable)
- [x] pgvector integration (hybrid built, ships off until index built)
- [x] Reciprocal Rank Fusion
- [x] Exact dish and restaurant lookup
- [x] Prompt injection data exclusion
- [x] Keyword retrieval benchmark
- [ ] Generate 3,000 actual embeddings
- [x] Semantic retrieval smoke verification (real-key embed, sane ranking)
- [ ] Hybrid RAG comparative evaluation

## Phase 5 — LangGraph Agent
- [x] LangGraph agent factory
- [x] Gemini model configuration
- [x] LangGraph StateGraph
- [x] langchain-mcp-adapters MultiServerMCPClient
- [x] Context engineering
- [x] Dynamic tool selection
- [x] Agent execution limits
- [x] Human approval application logic
- [x] Agent execution traces
- [x] Token usage tracking
- [x] Latency tracking
- [x] Chat API integration
- [x] Live Gemini execution
- [x] End-to-end natural-language ordering
- [x] Live prompt injection evaluation (in 40-intent run, 0 violations)

## Phase 6 — Memory, Feedback & Streaming
- [x] LangGraph MemorySaver checkpointer
- [x] Episodic order memory
- [x] User-isolated memory
- [x] Persistent approval state
- [x] Concurrent approval protection
- [x] Feedback loop instructions
- [x] Structured error handling
- [x] SSE streaming endpoint
- [x] Live cart event handling
- [x] Tool execution event streaming
- [x] Multi-turn cart edit verification (set_quantity/replace tests)
- [ ] Conversation history compaction
- [ ] Token-by-token text streaming

## Phase 7 — Frontend Engineering
- [x] Genie web app (genie-web/, single page, white+yellow, G-swirl logo)
- [x] Login / create-account gate before chat (taste saved to account)
- [x] Dynamic response layouts (gallery, compare table, sliders, follow-up chips)
- [x] Photos for all 46 base dishes
- [x] Responsive UI
- [x] Signup and login interface
- [x] User profile interface
- [x] Production streaming chat interface
- [x] Live cart panel (with calorie total)
- [x] Tool execution visualization
- [x] Order approval interface
- [x] Order tracking interface (SSE push, timeline)
- [x] Persistent frontend authentication

## Phase 8 — Evaluation & Observability
- [x] Pytest regression suite (93 passing, 1 skipped)
- [x] Dataset integrity tests
- [x] Guardrail unit tests
- [x] Retrieval baseline evaluation
- [x] Agent runtime simulation tests
- [x] Agent Eval integration (evals/agent_eval.py EvalSet export + scoring)
- [x] Execute all 40 intents using live agent
- [x] End-to-end task success rate (evals/EVALS.md)
- [x] Actual guardrail violation measurement (0)
- [x] Actual LLM cost evaluation (token usage in live_results.json)
- [x] Observability: /api/metrics, /health, structured trace + token/latency per turn
- [x] Final evaluation report (evals/EVALS.md)

## Phase 9 — Deployment & Documentation
- [x] README.md
- [x] ARCHITECTURE.md
- [x] Environment configuration template
- [x] Git ignore configuration
- [x] Dockerfile
- [x] Docker Compose (app + PostgreSQL)
- [x] GitHub Actions CI (pytest on push/PR)
- [ ] Production PostgreSQL deployment (Supabase — owner step)
- [ ] Backend deployment (Render — owner step)
- [x] MCP server deployment (same process/URL as backend)
- [x] Frontend deployment (same process/URL)
- [ ] Public live link verification (after deploy)
- [x] AI usage log
- [x] Final security audit (scripts/security_audit.py — clean)
- [ ] Technical walkthrough preparation
- [ ] Competition submission (26 Dec evening)

## Bonus Features
- [x] Hinglish ordering (replies in Hinglish when user writes Hinglish)
- [x] Voice ordering (Web Speech API input)
- [x] Live order tracking push events (SSE /api/orders/{id}/track)
- [x] Group ordering (shared link, per-friend guardrails)
- [x] Calorie-aware recommendations (data/calories.json, INDB/ICMR-NIN)
