# Twiggy Genie

AccioJob India AI Open · Round 2 · AI Engineer (Build)

A food-ordering agent with guardrails in code: commerce backend + MCP server
(7 tools) + Genie chat on the same tools, one process, one URL
(`/` Genie, `/api`, `/mcp`, `/health`). Allergen/diet/budget/closed checks and
the confirmation-id flow are enforced in code, never in the prompt.

- [CHALLENGES.md](CHALLENGES.md) — errors, bottlenecks and how we solved them
- [evals/EVALS.md](evals/EVALS.md) — 40-intent live eval results (0 guardrail violations)
- [ARCHITECTURE.md](ARCHITECTURE.md) · [DEPLOY.md](DEPLOY.md) · [AI_USAGE_LOG.md](AI_USAGE_LOG.md)

Bonuses: group orders via shared link, calorie-aware dishes
(`data/calories.json`, INDB/ICMR-NIN based estimates), Hinglish replies.

## Run locally

Python 3.11+ recommended. From this directory:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.app.main:app --port 8000
```

Open http://localhost:8000. The default SQLite file `twiggy.db` is automatically created and seeded. For PostgreSQL, set `DATABASE_URL` in the environment **before** starting either process:

```bash
export DATABASE_URL='postgresql://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require'
```

Do not commit connection strings. `.env.example` is documentation; the current code does not automatically load `.env`. On Windows PowerShell use `$env:DATABASE_URL = '...'`. Both API and MCP processes must use the same database (or the default absolute SQLite path). PostgreSQL is the intended deployment database. The Phase 2 additive upgrade supports existing Phase 1 databases; see migration notes below.

## MCP server (see Phase 3 notes below)

In another terminal with the same environment and virtual environment:

```bash
python mcp-server/server.py
curl -X POST http://localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Delhi","budget":500}'
```

MCP endpoint: `http://localhost:8001/mcp`. Configure the client with a bearer token obtained above. There are exactly seven tools, unchanged from the starter.

```json
{"mcpServers":{"twiggy":{"url":"http://localhost:8001/mcp","headers":{"Authorization":"Bearer <token>"}}}}
```

MCP integration has not yet been exercised with a real client in the build environment. The legacy Genie chat route is disabled by default; set `ENABLE_LEGACY_GENIE=1` only for local baseline testing. LangGraph discovery and runtime are not yet verified. Do not expose the current development build publicly.

## Tests

```bash
python -m pytest tests -q
```

Tests force an isolated temporary SQLite database; production configuration is not used. They cover the original API and guardrail checks plus dataset validation, token/cart/order persistence, confirmation expiry and invalidation, replay, concurrent placement and cross-user isolation. PostgreSQL live behavior remains to be verified separately.

`python evals/run_evals.py` runs the starter's rule-based agent on 40 intents and writes `evals/results.json`. This is a diagnostic baseline, not a valid final task-success evaluation. It does not exercise real LLM or MCP calls and its guardrail audit is incomplete.

## Phase 1 baseline status (see Phase 2 updates below)

| Component | Status |
|---|---|
| Data schema, ingestion and ID preservation | Implemented; SQLite tested |
| PostgreSQL configuration | Implemented; live integration untested |
| Token/cart/order persistence | Implemented; SQLite tested |
| Negative quantity and over-budget cart protection | Implemented; tested |
| Expiring, user-bound, single-use confirmation | Implemented; SQLite tested |
| Real MCP client and typed outputs | Pending |
| Signup/login and secure eval endpoint abuse controls | Pending |
| Actual ETA, search filters, cart edits | Pending |
| Hybrid RAG embeddings, FTS and ranking | Pending; structured search text prepared |
| LLM harness, streaming, approval UI | Pending |
| Full evaluations, deployment | Pending |

## AI usage log

- Original scaffold: existing supplied project.
- Phase 1: AI-assisted database schema, data validation, transactional service changes and regression tests using the Ponytail approach. Review, understand and verify the changes yourself before committing or declaring them in the competition. No live deployment or Git commits were made by this assistant.

## Phase 2 — commerce and deterministic policy

Phase 2 preserves the original catalog and the seven MCP tool names. The local API remains runnable without an LLM key. From a Phase 1 database, startup adds the `accounts` table and the `confirmations.snapshot_hash` column; old previews must be regenerated. Back up a database before upgrading. This additive migration is intentionally small, not a complete migration framework.

### New user endpoints

```bash
curl -X POST http://localhost:8000/api/auth/signup -H 'Content-Type: application/json' \
  -d '{"email":"demo@example.com","password":"example-password-123","profile":{"diet":"veg","allergens":["peanut"],"city":"Delhi","budget":500,"address":"Demo address"}}'
```

The example creates a local account; it is not a pre-created test login. `POST /api/auth/login` accepts email and password and issues a new bearer token, revoking the old token for subsequent requests. `GET /api/profile` returns the authenticated profile. `POST /api/eval/token` is unchanged for the evaluator. Passwords use Argon2id; only a SHA-256 hash of each random bearer token is stored. Auth rate limiting, session expiry, logout and abuse controls for the public evaluator endpoint are still needed before production deployment.

### Commerce operations

`GET /api/restaurants` accepts `query`, `cuisine`, `veg_only`, `max_price`, `min_rating`, `city`, `max_eta_min`, `limit`. Search defaults to the profile city and applies price, diet, allergen, availability and ETA constraints to the **same dish** before ranking restaurants. The menu returns all dish records with `eligible` and `ineligible_reason`. Restaurant descriptions remain in the source/database but are not exposed to the agent through search/menu responses. This is an initial prompt-injection mitigation, not a proof of general injection resistance.

ETA uses dish preparation minutes plus three minutes per kilometre of haversine distance, rounded up. Supply optional `lat` and `lng` in the profile for address coordinates. Otherwise the simulator uses the centroid of restaurants in the profile city. There is no geocoding or live traffic. Restaurant ETA is the minimum over matching dishes; it is not a promise for every dish in that restaurant. Explicit city search and direct-ID tools preserve the starter's contract; delivery-area enforcement is not implemented.

`POST /api/cart/add` and the same MCP tool accept these backward-compatible optional parameters:

| operation | meaning |
|---|---|
| add | increment by `quantity` (default) |
| set_quantity | set an existing item's total quantity |
| remove | remove the entire existing line |
| replace | remove `replace_dish_id`, add `dish_id` with `quantity` in one transaction |

Quantity is 1–10 per dish; total units ≤20. A failed edit keeps the previous cart and preview unchanged. A successful edit invalidates the preview. Removing a line is permitted even if other lines are now unsafe, to allow correction. A preview and placement re-read current catalog rows; a five-minute single-use confirmation also binds the exact cart line/price snapshot, so an equal-total price change cannot bypass re-preview. No client-supplied price is trusted. Unknown allergens fail closed. Budget is a hard cap in this phase: no model-controlled override; explicit user-approved budget changes are not yet implemented.

The status simulator persists monotonic progression on reads (one minute per stage). `POST /api/orders/{order_id}/cancel` is a direct user endpoint, not an eighth MCP tool; it permits cancellation in placed/preparing states only. Genie must not invoke this private path. No real purchases or delivery services are connected.

### Phase 2 verification

Run `python -m pytest tests -q`. Local SQLite tests cover authentication, cart edit rollback, quantity limits, same-dish filters, coordinate ETA, live catalog closure, line-price snapshot validation, unsupported allergens, cancellation isolation, prompt-injection description omission and Phase 1 upgrade. PostgreSQL, MCP transport and real LLM integration have not been tested here. The pre-existing evaluation output was removed because it is stale; the diagnostic runner remains, but it is not the final evaluation harness.

Genie is still a rule-based prototype that calls service functions directly; natural-language cart editing and the required MCP client path are pending. The seven wrapper names are unchanged; optional schema extensions should be checked against any official schema supplied by organizers. This build is not submission-ready.

### AI usage log (Phase 2)

AI-assisted commerce refactor, authentication, additive migration, deterministic guardrails, regression tests and documentation. No deployment, remote repository changes or simulated competition scores. Review and understand each change before submission.

## LangGraph agent (after Phase 2)

LangGraph is the selected agent framework. Phase 1/2 data, authentication and
commerce services are deliberately unchanged. The new `backend/app/langgraph_agent.py`
constructs an `LlmAgent` with two disjoint native `McpToolset` allowlists (six
ordinary tools and the approval-gated `place_order`). The bearer header belongs
to the individual user, not the prompt or a global agent instance. No additional
MCP server tools or private commerce shortcuts are introduced by this module.

This section describes the historical Phase 2 migration. See Phase 5 below for the current runtime and approval architecture.

Install optional LangGraph dependencies in a clean Python 3.11 environment:

```bash
pip install -r requirements-agent.txt
```

Set `GOOGLE_API_KEY`, `GOOGLE_GENAI_USE_VERTEXAI=FALSE`, `GENIE_MODEL` and
`MCP_URL` in the process environment before the eventual model run. Do not commit
keys. The following smoke check needs no Gemini API call: start both servers
as above, obtain an evaluator token, set `TWIGGY_TEST_TOKEN` to that token, then
run `python -m backend.app.langgraph_agent`. It should print exactly seven tool names.
The dependency range is provisional until the LangGraph and FastMCP packages can be
installed and tested together.

AI usage log: added native LangGraph agent factory, per-user MCP configuration, tool
allowlists, separate order confirmation configuration and regression tests.
Actual SDK construction/transport and live LLM runs are not verified in the
build environment. The test suite skips SDK construction if LangGraph is unavailable.


## Phase 3 — authenticated MCP and typed results (current status)

- FastMCP 2.14.5 is selected to avoid breaking major-version changes. This is a direct dependency pin, not a fully tested lockfile.
- The MCP HTTP endpoint uses the framework's native opaque bearer-token verifier backed by the same database as the Commerce API. Every tool re-resolves the authenticated user; no user ID or bearer token is accepted in tool arguments.
- Streamable HTTP is stateless, with JSON responses. The durable state is in the commerce database. The server binds to `127.0.0.1:8001` by default; set `MCP_HOST` and `MCP_PORT` for a container behind HTTPS.
- Exactly seven tool names are retained. Pydantic generates bounded input schemas and validates explicit object-shaped success/error output schemas in `backend/app/mcp_contract.py`. Error payloads remain flat (`{"error":"..."}`), and successful payloads retain their existing keys. No user credentials or free-text descriptions are returned in menu/search data.
- Existing domain rules and dataset IDs are unchanged. No eighth tool and no separate agent framework are introduced.
- The existing chat prototype is now opt-in via `ENABLE_LEGACY_GENIE=1` for local development only. It is not a compliant agent path. The future LangGraph StateGraph must use actual MCP calls and a trusted human approval flow. The backend preview ID alone cannot prove human consent for arbitrary external clients.

### External client setup

Start the API and MCP processes as described above, with the same `DATABASE_URL`. Use a fresh test token from `POST /api/eval/token`. In Claude Code, for local testing:

```bash
claude mcp add --transport http twiggy http://127.0.0.1:8001/mcp --header "Authorization: Bearer YOUR_TEST_TOKEN"
```

Run `/mcp` inside Claude Code, verify the seven tools, then ask to search restaurants and view the cart. Keep tokens out of screenshots, shared configuration, and Git history. For public deployment use HTTPS and configure an appropriate reverse proxy; this local configuration does not implement OAuth discovery or production rate limiting.

### Verify the real transport

```bash
python -m pip install -r requirements-agent.txt
python -m pytest tests/test_mcp_transport.py -q -rs
python -m pytest tests -q -rs
```

The transport tests launch a real MCP subprocess against an isolated temporary SQLite database, obtain tokens through the FastAPI endpoint, and test authentication, tool listing, structured results, two-user isolation, confirmation replay, and LangGraph discovery. They do not need a Gemini API key. They are skipped if the required SDK is not installed; skipped tests are not evidence of transport correctness.

Phase 3 local verification: 36 passed, 4 skipped (FastMCP and LangGraph unavailable in the build environment). Live PostgreSQL, external client connectivity and approval resumption still need verification. Do not count this as a completed live MCP deployment. All commerce guards remain deterministic; explicit budget override and real human consent for arbitrary external clients are still unresolved design items.

AI usage: AI-assisted typed MCP contracts, native bearer verification, transport integration test design and documentation; builder must inspect and understand the changes and independently verify the skipped tests before submission.

## Phase 4 — Hybrid retrieval

`search_restaurants` retains its existing arguments and restaurant response fields.
It now returns up to three `recommended_dishes` per restaurant (additive typed
output). Known exact restaurant/dish names and IDs bypass fuzzy retrieval; closed
or ineligible exact matches produce no results. Free-text ranking is restricted
to eligible IDs after city, cuisine, availability, price, rating, ETA, diet and
allergen checks. Cart and order policy checks remain independent.

Local SQLite keyword mode works with the existing dependencies. Run:

```sh
python -m pytest tests -q -rs
python -m evals.run_retrieval_evals --output evals/retrieval_baseline.json
```

The 10-case retrieval benchmark uses name-contains labels and known available
items. This is not an end-to-end agent score or semantic relevance benchmark.

For actual Hybrid RAG, use PostgreSQL with pgvector installed and a user allowed
to enable the extension (or have the database administrator enable it). Install
additional dependencies, set the environment in both backend and MCP processes,
then run the index builder from the project root:

```sh
pip install -r requirements-rag.txt
export DATABASE_URL='postgresql://USER:PASSWORD@HOST/DB'
export GOOGLE_API_KEY=<your AI Studio key>
python -m scripts.generate_embeddings
export RAG_MODE=hybrid
export RAG_STRICT=1
python -m evals.run_retrieval_evals --postgres
```

On PowerShell use `$env:DATABASE_URL = '...'` etc. rather than `export`. Keep real
credentials outside the repository. Environment values must be exported in the
shell (copying .env.example does not automatically load them).

Embeddings come from the hosted Gemini embedding API
(`gemini-embedding-001`, 768 dimensions, `RETRIEVAL_DOCUMENT` for dishes and
`RETRIEVAL_QUERY` for search words) — no local model is loaded, which is what
makes hybrid viable on the 512 MB free deploy tier; the earlier MiniLM +
sentence-transformers/PyTorch design was swapped out for exactly that reason.
The script dedupes identical documents, batches with free-tier pacing
(100 RPM / 30k TPM / 1,000 RPD), retries 429s, commits per batch and skips
already-indexed dishes, so a quota-stopped run resumes. It upserts one vector
per original dish ID into `twiggy_dish_embeddings` (recreating the table if an
old 384-dim version exists). Re-run after catalog text changes. Vectors are
checked against document hashes and the model identifier at search time. It uses
exact cosine distance, not ANN; 3,000 rows do not justify a separate vector service.
Postgres uses native full-text ranking and structured phrase priority, merged
with vector results using RRF. Hard filters (diet/allergen/budget/open/city) run
before ranking, and vector results are intersected with eligible IDs, so
retrieval can never surface an unsafe dish. `RAG_MODE=keyword` is the default;
hybrid additionally needs `GOOGLE_API_KEY` and a built index, and any embedding
failure logs a warning and falls back to keyword/FTS — search never breaks.
Strict mode raises errors; enable for integration verification. Similarity
threshold 0.45 is an initial heuristic, not calibrated.

Verification: mocked-client unit tests cover the embedding contract, dimension
checks, table migration, fallback and filter safety; a live smoke embedded
three dishes plus a query through the real API (768 dims, paneer query ranked
the paneer dish first). The full 3,000-dish index build against Supabase and a
hybrid benchmark are still pending. The original catalog has no ingredients or
nutrition facts, so semantic suggestions cannot establish these properties or
absence of cross-contamination. See Phase 5 below for the current LangGraph
chat runtime.


## Phase 5 — LangGraph Genie runtime (current)

The default `/api/genie/chat` now invokes `backend/app/langgraph_runtime.py`, which uses LangGraph StateGraph, per-user native MCP toolsets and InMemorySessionService. It never falls back to direct commerce calls. The historical baseline, if explicitly enabled, is isolated at `/api/dev/legacy-chat`. The active LLM receives six tools. `place_order` remains the seventh public MCP tool but Genie calls it only from a separate authenticated approval endpoint, not from the model loop. This deliberately uses a smaller explicit UI approval boundary rather than implementing graph interruption/resumption. It validates structured preview tool responses, binds pending approval to the authenticated user and exact confirmation ID, and consumes the approval before sending the MCP request. The backend still enforces its own cart version, expiry and single-use constraints. Text alone does not approve an order. New chat turns invalidate prior pending approvals.

Install in a clean Python 3.11 environment, export GOOGLE_API_KEY and GENIE_MODEL, and start both processes with the same DATABASE_URL. Example (PowerShell):

```powershell
pip install -r requirements-agent.txt
$env:GOOGLE_API_KEY = 'YOUR_KEY'
$env:GENIE_MODEL = 'gemini-flash-latest'
$env:GOOGLE_GENAI_USE_VERTEXAI = 'FALSE'
$env:MCP_URL = 'http://127.0.0.1:8001/mcp'
uvicorn backend.app.main:app --port 8000
```

In another terminal with the same database setting, run `python mcp-server/server.py`. Open http://127.0.0.1:8000 in your browser. The development frontend uses a disposable eval profile (Delhi vegetarian, peanut allergy, ₹500), not production signup/login. Ask to view the cart, find a dish, add it, then preview. Click the displayed approval button to place the simulated order. No external delivery or payments occur. Tool call traces and returned cart summaries are displayed after the turn. API responses include measured latency and provider-reported tokens if available; there is no claimed model cost or task success rate yet.

Run `python -m pytest tests -q -rs`. The offline suite checks the event parser, authenticated API boundary, expiry, concurrent approval, replay, invalidation and error handling with fake graph events and fake network calls. To run the opt-in live model smoke test (may incur API charges), set RUN_LIVE_AGENT_TESTS=1 and a valid key, then run `python -m pytest tests/test_mcp_transport.py -v -rs`. The smoke test reads an empty test cart only. These tests do not yet verify model-based multi-turn accuracy or dense retrieval. Dependencies could not be installed in the build environment; FastMCP and LangGraph integration are not verified. Local sessions and pending approvals are in memory and require a single backend worker. Persistent sessions, approval recovery, streaming SSE, production authentication UI and complete evaluations remain upcoming. A timeout can leave an already-executed cart mutation or order; do not automatically retry mutations. The framework dependency range is provisional.

AI usage log (Phase 5): AI-assisted LangGraph StateGraph integration, approval boundary, event parsing, development UI, tests and documentation. No live model results were fabricated. Review and understand the implementation before submitting.

## Phase 6 — Persistent memory, feedback and SSE (current)

Phase 6 supersedes the Phase 5 in-memory session and approval implementation.
The active runtime now lazily creates Google's `DatabaseSessionService`, using
an asynchronous SQLAlchemy URL derived from `DATABASE_URL`. An optional
`CHECKPOINT_DATABASE_URL` can point at a separate SQLite/PostgreSQL session
store, including provider-specific async driver options. Do not log these URLs.
Install `requirements-agent.txt` (or `requirements-rag.txt` for dense retrieval)
in a clean Python 3.11 virtual environment. LangGraph owns its session schema; its
version range remains provisional until the real SDK tests pass. SQL tables
`genie_approvals` and `genie_memory` are additive and created by normal startup.
Run the existing two-process startup commands above. Keep one API worker:
per-user turn serialization is local to the process, not a distributed lock.
Use persistent storage; an ephemeral deployment filesystem loses SQLite state.
For hosted PostgreSQL verify asyncpg TLS options separately from psycopg options.

Genie now remembers only the most recent successfully approved MCP receipt:
order ID, restaurant ID, dish IDs, names, quantities and historical total. The
agent receives it as historical context, not as current menu data or permission
to order. This is not a learned preference ranking or complete order history;
orders placed directly from external MCP clients are not automatically copied.
Always revalidate via MCP. The order status must be retrieved from MCP; memory
is not authoritative for cancellations or current prices. LangGraph checkpoint events
persist by user ID and session ID; no context-window compaction is implemented.
The development UI still obtains a fresh eval identity on page reload; use the
same authenticated token to test persistence across backend restarts. Production
login UI, session selection and durable browser identity are future work.

Approval state is bound to the user and confirmation ID and is consumed with a
single conditional SQL DELETE RETURNING before network I/O. No retry is added
for uncertain mutations; a failed memory write after a successful order does
not misreport order failure. The commerce confirmation remains independently
validated. Pending approvals survive a process restart until expiry, provided
the caller retains the same identity and confirmation ID. The receipt memory is
best effort; a crash after order placement but before the memory write can leave
it stale. No tokens or API keys are written into Genie memory.

`POST /api/genie/chat/stream` accepts the same authenticated JSON body as chat and
returns `text/event-stream`: `tool` (call or result), `cart` (validated snapshot),
`final` (normal response plus any approval preview), or `error` (safe message).
The UI reads the POST stream using fetch, updates traces and cart as events arrive,
and only displays approval from a final validated turn result. This is tool/event
streaming, not token-by-token text generation. A disconnect or timeout may leave
an already-completed mutation; inspect the cart before retrying. No new MCP tools
or direct commerce path are introduced. JSON chat remains available for evals.

Run `python -m pytest tests -q -rs`. The new test suite checks persistent approvals
across database connections and runtime recreation, atomic single-use claims,
receipt isolation, failed-order memory exclusion, URL conversion, feedback traces,
and authenticated SSE event framing and safe errors. The real LangGraph checkpoint test
requires Google LangGraph and aiosqlite; the live Gemini and FastMCP tests described in
Phase 5 remain outstanding. PostgreSQL and dense RAG integration are still not
verified. The SQLite tests do not prove multi-process turn ordering or streaming
through a production proxy.

AI usage log (Phase 6): AI-assisted persistent session configuration, SQL approval
and receipt storage, feedback, SSE endpoint and browser adapter, tests and docs.
