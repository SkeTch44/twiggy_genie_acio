# Twiggy Genie — build checklist (updated 23 Dec 2026)

## Phase 1 — Data Engineering
- [x] Original dataset ingestion
- [x] 120 restaurants and 3,000 dishes
- [x] Data validation and normalization
- [x] Database schema
- [x] Persistent database storage
- [x] Search text preprocessing
- [x] PostgreSQL support (via DATABASE_URL; SQLite default)
- [ ] Versioned database migrations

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
- [ ] Authentication rate limiting
- [ ] Explicit budget override approval
- [ ] Session expiry and token revocation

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
- [ ] PostgreSQL full-text search
- [ ] Sentence Transformer integration
- [ ] Embedding generation script
- [ ] pgvector integration
- [x] Reciprocal Rank Fusion
- [x] Exact dish and restaurant lookup
- [x] Prompt injection data exclusion
- [x] Keyword retrieval benchmark
- [ ] Generate 3,000 actual embeddings
- [ ] Semantic retrieval verification
- [ ] Hybrid RAG comparative evaluation

## Phase 5 — Google ADK Agent
- [x] Google ADK agent factory
- [x] Gemini model configuration
- [x] ADK Runner
- [x] ADK McpToolset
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
- [x] ADK DatabaseSessionService
- [x] Episodic order memory
- [x] User-isolated memory
- [x] Persistent approval state
- [x] Concurrent approval protection
- [x] Feedback loop instructions
- [x] Structured error handling
- [x] SSE streaming endpoint
- [x] Live cart event handling
- [x] Tool execution event streaming
- [ ] Actual multi-turn memory verification
- [ ] Conversation history compaction
- [ ] Token-by-token text streaming

## Phase 7 — Frontend Engineering
- [x] Basic HTML development interface
- [ ] React + TypeScript application
- [ ] Tailwind CSS
- [x] Responsive UI
- [x] Signup and login interface
- [x] User profile interface
- [x] Production streaming chat interface
- [x] Live cart panel (with calorie total)
- [x] Tool execution visualization
- [x] Order approval interface
- [ ] Order tracking interface
- [x] Persistent frontend authentication

## Phase 8 — Evaluation & Observability
- [x] Pytest regression suite (69 passing)
- [x] Dataset integrity tests
- [x] Guardrail unit tests
- [x] Retrieval baseline evaluation
- [x] Agent runtime simulation tests
- [ ] ADK Eval integration
- [x] Execute all 40 intents using live agent
- [x] End-to-end task success rate (evals/EVALS.md)
- [x] Actual guardrail violation measurement (0)
- [x] Actual LLM cost evaluation (token usage in live_results.json)
- [ ] Production observability
- [x] Final evaluation report (evals/EVALS.md)

## Phase 9 — Deployment & Documentation
- [x] README.md
- [x] ARCHITECTURE.md
- [x] Environment configuration template
- [x] Git ignore configuration
- [x] Dockerfile
- [ ] Docker Compose
- [ ] GitHub Actions CI
- [ ] Production PostgreSQL deployment (Supabase — owner step)
- [ ] Backend deployment (Render — owner step)
- [x] MCP server deployment (same process/URL as backend)
- [x] Frontend deployment (same process/URL)
- [ ] Public live link verification (after deploy)
- [x] AI usage log
- [ ] Final security audit
- [ ] Technical walkthrough preparation
- [ ] Competition submission (26 Dec evening)

## Bonus Features
- [x] Hinglish ordering (replies in Hinglish when user writes Hinglish)
- [ ] Gemini Live voice ordering
- [ ] Live order tracking push events
- [x] Group ordering (shared link, per-friend guardrails)
- [x] Calorie-aware recommendations (data/calories.json, INDB/ICMR-NIN)
