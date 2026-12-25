# Architecture — Phase 2 (with Phase 1 baseline)

```mermaid
flowchart TD
    API[FastAPI + Genie v0] --> S[Shared commerce functions]
    MCP[FastMCP scaffold] --> S
    S --> G[Deterministic guardrails]
    S --> DB[(PostgreSQL or local SQLite)]
    Data[Original JSON] --> V[Pydantic validation + seed]
    V --> DB
    DB --> C[Read-only catalog cache]
    C --> S
```

The current Genie bypasses actual MCP transport. The target architecture will route Genie through an MCP client; both external clients and Genie will then use the seven exposed tools. Do not claim the current architecture meets that requirement yet.

## Data model

- `restaurants`: authoritative metadata, coordinates and opening status.
- `dishes`: original ID, restaurant foreign key, integer rupee price, strict diet classification, allergens, raw numeric spice, normalized spice and derived search text. No invented ingredients or nutritional facts.
- `users`: unique hashed bearer token and JSON profile. Raw tokens are not stored.
- `carts`: one row per user, restaurant foreign key, JSON dish quantities and monotonic version.
- `confirmations`: user foreign key, cart version, total and expiration timestamp.
- `orders`: user foreign key, immutable item/price snapshot, status and placement time.

The cart and order item collections use JSON rather than separate line-item tables to preserve the existing service interfaces. User and restaurant relationships remain relational. This is appropriate for small, bounded simulated carts. Initial schema creation is idempotent; it inserts missing catalog IDs without overwriting existing rows. Use versioned migrations for subsequent schema changes.

## Transaction boundaries

A cart write, preview or placement acquires the user cart lock (`SELECT ... FOR UPDATE` on PostgreSQL; `BEGIN IMMEDIATE` on SQLite). Mutations validate the projected total before saving. Preview replaces the prior confirmation with a five-minute, cart-version-bound confirmation. Placement validates again and inserts the order, consumes the confirmation and clears the cart in one transaction. Failed or cross-user calls cannot consume another user's confirmation.

A preview ID is not proof of human approval: trusted approval UI and the agent execution policy remain pending. Budget overrides are not yet supported; over-budget additions are blocked instead of letting the model waive the policy.

## Retrieval foundation

One search text per dish, derived from dish name, cuisine, diet and spice. Restaurant descriptions are retained verbatim in the database but excluded from this search text (injection defence: menu text is data, never instructions). Embeddings, PostgreSQL full-text search, pgvector and hybrid fusion are implemented in `backend/app/retrieval.py` (see Phase 4 below). Exact filtering and commerce rules remain deterministic regardless of retrieval quality.

## Phase 1 baseline limits (see Phase 2 amendments below)

The small static catalog is cached on startup; changes to catalog data require restart of each process. ETA still uses the starter's simulated distance. User-profile validation and authorization are not yet complete, and there is no actual login, agent approval UI, MCP integration test or live PostgreSQL test. The status simulator computes status from placement time. The local SQLite tests do not prove PostgreSQL behavior. No production readiness is claimed.

## Phase 2 amendments (supersede Phase 1 limitations where noted)

- The authoritative commerce search and cart/order validation now read catalog records from SQL rather than relying on the startup cache. The cache remains for the prototype agent and city-centroid estimates only. PostgreSQL shared catalog locks protect validation while the per-user cart lock serializes mutations; SQLite uses an immediate transaction. PostgreSQL locking is not yet integration-tested.
- `accounts` adds a unique email and Argon2id password hash linked to the user. Login rotates a high-entropy bearer token. Profiles are validated and allergen aliases normalized. No model-supplied user ID is accepted by API or MCP wrappers.
- `confirmations.snapshot_hash` binds the cart line identities, quantities, names and prices as well as the total and cart version. Migration is an additive column check under the existing startup lock. Old snapshots are invalidated.
- Search evaluates combined constraints at the dish level and ranks matching restaurants by rating, then ETA and ID. Haversine distance with catalog city-centroid fallback replaces the constant ETA. No live routing, geocoding or delivery-radius enforcement.
- `add_to_cart` optionally supports atomic set/remove/replace; rejected edits leave the database untouched. Search and menu suppress free-text restaurant descriptions while retaining source data. The order simulator persists progression and a direct user cancellation endpoint can terminate eligible orders.
- The hard budget cap and no-known-allergen policy are independent of the model. Missing or unsupported allergen categories cannot be verified and are rejected. Empty dataset allergen lists are not a real-world cross-contact guarantee.
- Seven MCP names retained, but transport tests, typed output schemas, actual Genie MCP calls, explicit user consent, Hybrid RAG, agent runtime, deployment and final evaluation remain future phases. The status simulator is read-driven, not a scheduled worker.

## Selected agent runtime: LangGraph

Target: Genie UI -> authenticated FastAPI chat handler -> LangGraph StateGraph / per-user
SessionService -> native McpToolset (Streamable HTTP) -> existing FastMCP server
-> commerce service and deterministic policies -> PostgreSQL. External clients
enter at the same MCP server. Hybrid RAG will live inside catalog search, not in
the model's authorization logic. UI approval is an additional Genie-side
approval boundary; backend preview/confirmation validation remains required.

The migration foundation adds an agent factory with a distinct approval-gated
place_order toolset. It is not wired into the active chat endpoint. The final
runtime must bind sessions to authenticated user IDs, handle actual approval
responses outside the model, close connections, and never fall back silently to
the legacy direct-service agent. No changes to the Phase 1/2 database schema or
commerce behavior are needed for selecting LangGraph.


## Phase 3 — MCP boundary

The selected FastMCP runtime owns JSON-RPC and Streamable HTTP. It verifies opaque tokens against the shared commerce database through `TwiggyTokenVerifier`. The seven tool functions recheck identity and call the existing service functions. `mcp_contract.py` validates success and error outputs, preserving the flat JSON keys; no model-generated credentials or user ID are accepted. The stateless transport avoids maintaining per-user MCP session state. The old Genie chat route is disabled unless the developer explicitly enables it; the LangGraph factory remains the foundation for the next agent integration phase. This prevents accidental reliance on the non-MCP prototype by default. Transport tests exist but require installed SDKs; no live deployment was verified.

## Phase 4 retrieval boundary

The existing `search_restaurants` service owns eligibility, then invokes
`backend/app/retrieval.py` with eligible dish/restaurant pairs. Exact known
catalog names and IDs use deterministic matching; blank search retains original
restaurant ranking. Other queries use lexical ranking (native PostgreSQL FTS
when configured), optionally pgvector cosine ranking, then reciprocal rank
fusion. Only eligible IDs can be returned. The output adds a bounded list of
three recommended dishes per restaurant, retaining all prior fields and tool
names. Retrieval does not mutate state or replace policy validation. The vector
index uses curated catalog text, not adversarial descriptions. Embeddings are
hosted: Gemini `gemini-embedding-001` at 768 dimensions
(`RETRIEVAL_DOCUMENT`/`RETRIEVAL_QUERY`), so no model loads in the 512 MB
deploy process — this replaced the original MiniLM/sentence-transformers
design. `RAG_MODE=keyword` is the default; hybrid needs PostgreSQL/pgvector, a
built index (`scripts/generate_embeddings.py`, batched/resumable) and
`GOOGLE_API_KEY`, and any embedding failure falls back to keyword/FTS. SQLite
is the verified keyword baseline; the full Supabase index build and hybrid
benchmark are pending. No additional service or agent framework is needed.


## Phase 5 — active agent runtime

```
Genie UI -> authenticated /api/genie/chat -> LangGraph StateGraph -> six MCP tools
Genie UI -> explicit approval endpoint -> MCP place_order (seventh tool)
External MCP clients --------------------> same seven-tool server
MCP -> service/guardrails -> shared database
```

The model does not receive an order-placement tool in the active runtime. Only a successful structured preview event can arm the user-bound, short-lived approval; the authenticated approval request consumes it once before network I/O. The backend independently revalidates the cart. LangGraph MemorySaver checkpointer stores conversation events by authenticated user ID, and each turn creates a separate bearer-authenticated toolset. A fixed pool of asyncio locks serializes requests locally. Eight model calls and a 60-second chat timeout bound execution; no application-level automatic retries are added. The UI uses textContent rather than interpreting model HTML. This is a single-process development design; persistence, streaming, recovery, and live integration testing remain pending. The historical agent-factory discovery function still checks all seven tools but is not the active chat path.

## Phase 6 — durable Genie state and streaming

```
Browser -> authenticated POST chat/stream -> GenieRuntime -> LangGraph StateGraph -> MCP
         <- tool/cart/final/error events <- validated graph events
                    |                       |
                    |                       +-- LangGraph MemorySaver checkpointer
                    +-- GenieState (SQL approval + last successful receipt)
Browser -> approve -> atomic SQL claim -> MCP place_order -> receipt memory
```

The two new application tables are keyed by authenticated user ID. GenieState
stores the validated preview snapshot and wall-clock expiry; DELETE RETURNING
claims it exactly once across connections. The commerce database still enforces
cart version, price and confirmation checks. A successful placement stores a
bounded historical receipt as a convenience, never as authorization. LangGraph owns
session state, not custom transcript plumbing. The existing local lock pool
requires a single API worker; database atomic approval claims do not serialize
entire agent turns across workers. Session persistence does not imply context
compaction or guaranteed order receipt recovery after a crash. Streaming sends
validated tool metadata/cart snapshots and a final response; it does not expose
raw credentials or internal reasoning, and is not token-by-token text streaming.
Transport failures are not automatically retried. All seven MCP tools and original
catalog records remain unchanged. SDK, PostgreSQL and production proxy testing
are still required.
