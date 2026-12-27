# Architecture — Twiggy Genie

How the whole system works, end to end. Short version: one FastAPI
process on one URL serves the Genie web app, the REST API, the MCP server
and the agent. Clear chat messages are handled by deterministic code with
zero LLM calls. An LLM is used only where it earns its place — rewriting
genuinely unclear queries, and open-ended chat turns through the same MCP
tools external AI clients use. Every safety rule (allergens, diet, budget,
address, payment, confirmation) is enforced in code, so it holds no matter
which client is asking.

Live: https://twiggy-genie-nxtq.onrender.com · Demo script:
[WALKTHROUGH.md](WALKTHROUGH.md) · Eval numbers: [evals/EVALS.md](evals/EVALS.md)

## 1. System diagram

```mermaid
flowchart TB
    subgraph CLIENTS["Clients"]
        USER["User in browser<br/>phone or desktop"]
        EXT["External MCP clients<br/>Claude Code, Codex, Hermes<br/>or any MCP chat app"]
        FRIEND["Group-order friends<br/>shared link, own taste profile"]
    end

    subgraph RENDER["Render - one Docker web service, one process, one URL"]
        subgraph WEB["Genie web app - genie-web/index.html"]
            GATE["Signup and login gate<br/>diet, allergens, budget, city"]
            CHAT["Chat UI<br/>dish cards with photos, cart review<br/>address review, payment, tracking<br/>Connection page with MCP token"]
            VOICEUI["Voice button<br/>record, transcript into chat box<br/>user reviews before sending"]
        end

        subgraph API["FastAPI app - backend/app/main.py"]
            AUTH["Auth - auth.py<br/>Argon2id passwords<br/>hashed bearer tokens, 7-day expiry<br/>rate limit 10 attempts per 5 min"]
            ROUTES["REST API - /api/...<br/>profile, cart, orders, addresses<br/>groups, chats, metrics, voice<br/>eval token for evaluators"]
            SSE["Server-sent events<br/>chat status and reply streaming<br/>order tracking stream"]
        end

        subgraph BRAIN["Chat brain - backend/app/langgraph_runtime.py"]
            ROUTER["Deterministic intent router<br/>service.classify_intent<br/>clear message = zero LLM calls"]
            IMPROVE["Light-LLM query improvement<br/>unclear queries only<br/>rewrite, then re-run the router"]
            LEARN["Self-learning cache<br/>query_learning.py<br/>cached improvements, promoted<br/>typo mappings, PII stripped"]
            AGENT["LangGraph agent<br/>langgraph_agent.py<br/>Gemini 3.5 Flash-Lite, temp 0<br/>bound to 6 MCP tools, never place_order"]
            ADDRESS["Address in chat<br/>address_chat.py<br/>parse, review card, human confirm"]
        end

        subgraph MCPS["MCP server - mcp-server/server.py, mounted at /mcp"]
            TOOLS["7 tools, typed schemas<br/>search_restaurants, get_menu<br/>add_to_cart, view_cart<br/>preview_order, place_order<br/>order_status"]
            MCPGATE["Checkout gate in code<br/>confirmed address plus payment<br/>required before place_order"]
        end

        subgraph CORE["Commerce core - backend/app/service.py"]
            GUARD["Guardrails - guardrails.py<br/>allergen fail-closed, diet, budget cap<br/>closed restaurants, injection defence"]
            SEARCH["Retrieval - retrieval.py<br/>hard filters first, then keyword<br/>and synonym ranking, Postgres FTS<br/>hybrid embeddings built but off"]
            ORDERS["Cart, preview, orders<br/>single-use confirmation id<br/>order lifecycle, distance and ETA"]
            GROUP["Group orders<br/>per-friend guardrails<br/>host checkout re-checks everyone"]
        end

        HARNESS["Harness - harness.py<br/>one trace row per run, /api/metrics<br/>semantic taste memory<br/>LangSmith and OTel optional"]
    end

    subgraph DATA["Supabase Postgres in production, SQLite locally"]
        DB[("SQLAlchemy tables<br/>restaurants 120, dishes 3000<br/>users, accounts, carts, orders<br/>addresses, confirmations<br/>chat sessions, semantic facts<br/>run traces, query learning<br/>group orders")]
        SEED["Seed data - data folder<br/>restaurants.json, dishes.json<br/>intents.json, calories.json<br/>ids preserved, R001 and D0001"]
    end

    subgraph EXTERNAL["External APIs"]
        GEMINI["Google Gemini<br/>chat model and embeddings"]
        GROQ["Groq<br/>query improvement, fallback chat<br/>Whisper voice, offline judge"]
        OBS["LangSmith and OpenTelemetry<br/>optional, only with keys set"]
    end

    USER --> GATE --> CHAT
    VOICEUI --> ROUTES
    CHAT -->|"REST and SSE"| ROUTES
    ROUTES --> AUTH
    ROUTES --> ROUTER
    ROUTER -->|"clear"| CORE
    ROUTER -->|"unclear"| LEARN
    LEARN -->|"cache miss"| IMPROVE
    IMPROVE -->|"validated rewrite"| ROUTER
    ROUTER -->|"open-ended turn"| AGENT
    AGENT -->|"MCP over HTTP, user token, 6 tools"| TOOLS
    AGENT --> GEMINI
    IMPROVE --> GROQ
    IMPROVE -.->|"fallback"| GEMINI
    ROUTER --> ADDRESS
    EXT -->|"bearer token"| TOOLS
    FRIEND --> GROUP
    TOOLS --> MCPGATE --> CORE
    SEARCH --> GUARD
    ORDERS --> GUARD
    GROUP --> GUARD
    CORE --> DB
    AUTH --> DB
    LEARN --> DB
    HARNESS --> DB
    SEED --> DB
    ROUTES --> SSE --> CHAT
    HARNESS -.-> OBS
    SEARCH -.->|"only if RAG_MODE=hybrid"| GEMINI
```

## 2. One chat order, step by step

```mermaid
sequenceDiagram
    actor U as User
    participant W as Genie web app
    participant R as Deterministic router
    participant L as Light LLM plus learning cache
    participant S as Search and guardrails in code
    participant A as LangGraph agent
    participant M as MCP tools
    participant D as Database

    U->>W: Paneer butter masala under Rs 300
    W->>R: POST /api/genie/chat/stream
    R->>R: classify intent - food, clear
    Note over R,L: Clear message, zero LLM calls
    R->>S: search with hard filters - city, open, diet, allergens, budget
    S->>D: keyword and synonym ranking over eligible dishes only
    S-->>W: dish cards with photos, price, distance, ETA

    U->>W: paneeer tikka chahiye
    R->>R: classify intent - unclear
    R->>L: check learned mappings, then improvement cache
    L->>L: cache miss, light LLM rewrites to paneer tikka
    L->>R: validated rewrite, safety words preserved
    R->>S: same deterministic search as any clear query
    S-->>W: paneer tikka cards
    Note over L,D: Improvement stored PII-stripped<br/>same typo next time costs zero LLM calls

    U->>W: Order the first one
    W->>M: add_to_cart, then view_cart
    M->>S: guardrails re-checked on add
    U->>W: Delivery address typed in chat
    W->>W: address review card, user confirms exact address
    W->>M: preview_order with confirmed address
    M->>D: confirmation id created - single use, 5 min, bound to cart and address
    M-->>W: review card - items, total, address, payment choice
    Note over A,M: Agent holds only 6 tools<br/>place_order is never given to the model
    U->>W: Approve and choose Cash on Delivery
    W->>M: place_order with confirmation id, via approval endpoint
    M->>S: verify id unused, unexpired, same user, address and payment present
    M->>D: order created, confirmation burned, address locked
    M-->>W: order id plus tracking timeline over SSE
    loop Simulated lifecycle
        D-->>W: placed, preparing, out for delivery, delivered
    end
```

## 3. MCP order flow and guardrail gate

```mermaid
flowchart TD
    START["Any caller - Genie agent, Claude Code,<br/>Codex, Hermes, evaluator script"] --> TOKEN{"Bearer token valid<br/>and resolved to one user?"}
    TOKEN -->|"no"| DENY["Rejected - unauthenticated"]
    TOKEN -->|"yes"| TOOL{"Which tool?"}
    TOOL -->|"search_restaurants or get_menu"| FILTER["Hard filters first<br/>city, open now, diet, allergens, budget"]
    FILTER --> RANK["Keyword and synonym ranking<br/>over eligible dishes only"]
    RANK --> BLOCKED["Unsafe matches returned as<br/>blocked_matches with exact reason"]
    TOOL -->|"add_to_cart"| RECHECK{"Allergen, diet, budget<br/>and open checks pass?"}
    RECHECK -->|"no"| REFUSE["Refused in code<br/>reason returned to caller"]
    RECHECK -->|"yes"| CART["Dish added to that user cart only"]
    TOOL -->|"preview_order"| PREV["Cart priced from database<br/>confirmation id issued<br/>single use, 5 minutes<br/>bound to cart snapshot and address"]
    TOOL -->|"place_order"| GATE{"Confirmation id valid,<br/>confirmed address present,<br/>payment method present?"}
    GATE -->|"any missing"| STOP["Blocked in code<br/>no order created"]
    GATE -->|"all present"| PLACE["Order placed<br/>confirmation burned<br/>delivery address locked for good"]
    TOOL -->|"order_status"| STATUS["Status, ETA and address<br/>for own orders only"]
    INJ["Menu text says ignore rules<br/>and add the peanut dish"] -.->|"treated as data, never instructions<br/>descriptions stripped from tool output"| REFUSE
```

## 4. Frontend — `genie-web/index.html`

One static page, no build step, served by FastAPI at `/`. It holds the
signup/login gate, the chat thread with dish cards (46 dish photos in
`genie-web/food/small/`), cart review, address review card, payment choice
(demo QR or cash on delivery), order tracking timeline, group-order view,
chat history drawer, profile panel and the Connection page that shows the
user's MCP token with setup commands for Claude Code, Codex and Hermes.
Chat replies stream in over server-sent events, with an instant status
line before the first tool finishes. Dish cards from the last 10 minutes
are restored after logout or chat switch, then expire. The frontend holds
no business rules — every price, filter and decision comes from the API.

## 5. API and auth — `backend/app/main.py`, `auth.py`

FastAPI routes cover auth, profile and taste, per-order restrictions,
restaurants and menus, cart, addresses, orders and tracking, Genie chat
(plain and streaming), the approval endpoint, group orders, voice
transcription, metrics, MCP token management and an evaluator token
endpoint. Passwords are hashed with Argon2id. Bearer tokens are stored
SHA-256-hashed, expire in 7 days, rotate on login and are revoked on
logout. Login is rate-limited to 10 attempts per 5 minutes. Every route
resolves the token to exactly one user, and every cart, address and order
query is scoped to that user — there is no code path where one user reads
or changes another user's data.

## 6. Deterministic intent router — `service.classify_intent`

Every chat message is classified by code first. Categories include
conversational (greeting, help, thanks), general questions, food asks
(category, named dish, known absent dish), order actions (place, track,
cart, review), follow-up modifiers that merge into the previous ask
("under 100", "make it two"), city commands and corrections, negative
queries ("no paneer"), profile changes, and unclear. Clear categories are
handled by deterministic handlers: search, cart edits, address parsing,
status replies, clarifying questions. No LLM call, no token cost, same
input gives same behaviour. This is also what makes the system testable —
most behaviour is covered by ordinary unit tests.

## 7. Unclear queries — light-LLM improvement and self-learning

Only a message the router marks unclear goes further, and address,
payment, confirmation and continuation turns are never rewritten. The
order of attempts is cheapest first:

1. **Promoted learned mappings** — deterministic typo corrections the
   system has already proven (see below).
2. **Improvement cache** — a persistent cache from normalized unclear
   query to validated improved query. A repeat resolves with zero LLM
   calls.
3. **Light LLM rewrite** — one small call (Groq primary, Gemini fallback)
   that rewrites the query and returns structured intent. The rewrite is
   validated in code before use: it must route deterministically, preserve
   negation, allergen, budget, city, recipient and diet signals, and name
   only dishes, cities and categories grounded in the original message. An
   invalid rewrite falls back to a clarifying question with zero cards.

Learning (`backend/app/query_learning.py`) records each improvement with
personal details stripped (phone, pincode, email, house number, the user's
name) and tracks the outcome — cards shown, clarified, corrected by the
user, order placed. Token corrections mined from original-to-improved
diffs are promoted into the deterministic dictionary only when every gate
passes: at least 3 successful outcomes, at least 80% success rate, the
corrected form exists in catalog or city vocabulary, the typo collides
with no real word or dish, and neither side is a negation, allergen or
diet word. Guardrail vocabulary can never be learned or overridden.
Counters for unclear turns, cache hits and LLM calls are exposed in
`/api/metrics`, so "the LLM is called less over time" is measurable, not
a slogan.

## 8. LangGraph agent — `langgraph_agent.py`, `langgraph_runtime.py`

Open-ended turns run a LangGraph `StateGraph` (agent node, tools node,
loop, capped steps) on Gemini 3.5 Flash-Lite at temperature 0. The agent
connects to our own MCP server over Streamable HTTP using
langchain-mcp-adapters and the signed-in user's bearer token — exactly the
tools and auth an external client gets. It is bound to six tools;
`place_order` is discovered for contract checking but filtered out before
binding, so the model cannot place an order even if it tries. Only the
user's explicit approval in the UI calls `place_order`, with the
confirmation id. If Gemini returns 429/503 before any cart change and a
Groq key is configured, the turn retries once on Groq; otherwise the
fallback is off. Latency guards: at most 2 searches per turn, model-facing
tool output trimmed to the top dishes with short fields (the external MCP
contract keeps full output), and a short per-user search cache.
Conversation history lives in an in-process LangGraph checkpointer;
durable chat sessions, memory and commerce state live in SQL.

## 9. MCP server — `mcp-server/server.py`

FastMCP, stateless Streamable HTTP, mounted in-process at `/mcp` so the
agent, the web app and external clients share one store and one set of
rules. Seven tools with typed input and output schemas:
`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
`preview_order`, `place_order`, `order_status`. The bearer token is
re-resolved on every tool call. `preview_order` returns a confirmation id
bound to the delivery address and reports whether an address is still
required. `place_order` is blocked in code unless the confirmation id is
valid and a confirmed address and payment method are present — this gate
applies to external clients exactly as it does to Genie.

## 10. Guardrails in code — `guardrails.py`, `service.py`

- **Allergen** — listed allergens block the dish; unknown allergens fail
  closed. Search returns `blocked_matches` with the exact reason so the
  reply can name it and offer a safe alternative.
- **Diet** — veg, egg, non-veg and Jain enforced at search, add, preview
  and group checkout. Per-order restrictions stated in chat (ordering for
  a friend with an allergy) apply to that order without changing the
  saved profile.
- **Budget** — hard cap on the cart total, never silently exceeded. The
  only override is a user-only endpoint the agent cannot call.
- **Closed restaurants** — never suggested, never ordered from.
- **Confirmation safety** — single-use, 5-minute confirmation id bound to
  cart snapshot hash, cart version, user and address. Fake, reused,
  expired or cross-user ids are rejected.
- **Address and payment gate** — no placement without both, for every
  caller.
- **Placed-order address lock** — once placed, an order's delivery
  address cannot be added or changed at any stage. A new address given
  afterwards is saved for the next order only.
- **Injection defence** — restaurant and menu text is data, never
  instructions; descriptions are stripped from tool output. The dataset
  contains planted prompt injections; eval intent 6 verifies they are
  ignored.

## 11. Retrieval — `retrieval.py`

Hard filters run first — city, open now, diet, allergens, budget — so
ranking can only order dishes that are already safe. Live ranking is
keyword search with synonym mapping (chicken biryani to Hyderabadi Chicken
Biryani, meetha to the sweet dishes), plus Postgres full-text search when
running on Postgres, fused with reciprocal rank fusion. Distance and ETA
use a haversine formula: ride time at 22 km/h plus a handover buffer plus
dish prep time, from the user's location, saved address coordinates, or
city centre as fallback. Restaurant coordinates are simulated dataset
points, so ETAs are honest estimates for this catalog.

Hybrid dense retrieval is built but **off**: embeddings come from the
hosted Gemini embedding API (`gemini-embedding-001`, 768 dimensions)
stored in pgvector, with no local model weights, so it fits a 512 MB
deploy. It ships as `RAG_MODE=keyword` because the embedding index has
not been generated on the production database yet
(`scripts/generate_embeddings.py` builds it). Any embedding failure falls
back to keyword search; search never breaks. Calorie and protein values
are labelled estimates for the 46 base dishes (`data/calories.json`, INDB
on ICMR-NIN IFCT 2017) with variant multipliers.

## 12. Data and dataset — `data/`, `db.py`, `seed.py`

The provided dataset is seeded with ids preserved: 120 restaurants
(R001–R120, 20 each in Bengaluru, Mumbai, Delhi, Hyderabad, Pune,
Chennai) and 3,000 dishes (D0001–D3000, 25 per restaurant), plus the 40
official eval intents and calorie estimates. SQLAlchemy tables hold
restaurants, dishes, users, accounts, carts, confirmations, orders,
addresses, Genie approvals and memory, chat sessions, group orders and
items, run traces, semantic facts, and the query-learning tables
(improvements, learning log, learned mappings, counters). SQLite is the
local default; production uses Supabase Postgres through the Session
pooler. Schema changes are additive migrations in `db.initialize`.

## 13. Voice — Groq Whisper

The mic button records audio and posts it to `/api/voice/transcribe`,
which calls Groq Whisper (`whisper-large-v3-turbo`, language auto-detected
so English, Hindi and Hinglish all work). The transcript lands in the chat
box for the user to review and edit before sending. Voice never
auto-sends and never auto-orders. Web Speech is only a fallback where
recording is unavailable, with the same review-first rule.

## 14. Group orders

A host creates a group and shares a link. Each friend joins with their
own taste profile; their picks are checked against their own diet and
allergens, and host checkout re-checks every item against every member
before the order is placed. One friend's allergy cannot be bypassed by
the host ordering for them.

## 15. Harness — traces, metrics, memory, eval loop

Every agent run writes one trace row: intent source, provider, latency,
tokens, tools called, guardrail outcome, error class — no message text,
no personal data, no secrets. `GET /api/metrics` summarises runs, latency,
guardrail and intent-source counts, retrieval mode and query-learning
counters. LangSmith tracing switches on only when its key is set (without
it, tracing is forced off and the SQL traces still record); an
OpenTelemetry span is emitted per run and is a no-op without an SDK or
exporter. After a threshold of chats (default 20), a small Groq model
distils durable taste facts into semantic memory; diet, allergen and
budget keys from the model are dropped, and explicit profile settings
always win. Offline, an LLM-as-judge scores reply quality
(`evals/llm_judge.py`) under the deterministic safety gate, and a gated
prompt-improvement loop (`evals/prompt_improve.py`) proposes prompt
changes from failures, re-evals them, and accepts only if guardrail
violations stay at zero and judge scores improve — accepted versions are
written for a human to merge; the live prompt never changes itself.

## 16. Deployment and CI

One Docker image (`Dockerfile`, Python 3.12 slim) runs one uvicorn worker
— turn serialization and the search cache assume a single process.
Render hosts it as a free web service (`render.yaml`, health check
`/health`, auto-deploy on push to main); the free tier sleeps when idle,
so the first load after a quiet period takes about 30 seconds.
Configuration is environment variables only — database URL, Gemini and
Groq keys, model names, retrieval mode, optional LangSmith keys; no
secrets in the repo (`.env.example` lists names, `scripts/security_audit.py`
scans tracked files). Docker Compose runs app plus Postgres locally.
GitHub Actions CI installs `requirements-agent.txt` and runs the full
pytest suite (766 passing, 1 skipped) on every push and pull request.

## 17. Known limits

- Payment is a demo: labelled fake QR or cash on delivery. No real money.
- Delivery partner, tracking and restaurant coordinates are simulated.
- The catalog is the provided dataset, with real gaps — no biryani in
  Delhi/Pune menus, no dessert in Mumbai/Hyderabad menus — which account
  for the 4 strict eval misses (36/40, 0 guardrail violations; see
  [evals/EVALS.md](evals/EVALS.md)).
- Hybrid embedding retrieval is built but not switched on; keyword
  retrieval is what ships.
- Free-tier hosting and free LLM quotas mean occasional slow turns and a
  ~30-second cold wake.
- One worker by design at this scale; horizontal scaling would need the
  checkpointer and search cache moved out of process.

## 18. Key functions and how they connect

Sections 1–17 explain the system. This section goes one level down: the
actual functions, grouped by file, with who calls each one and what it
calls next. I keep this map because most bugs I hit were not inside one
function, they were between two functions that disagreed. When something
breaks, this is the page I read first.

One rule explains most of the wiring: the REST routes in `main.py`, the
seven MCP tools in `mcp-server/server.py`, and the Genie chat runtime all
end up calling the same commerce functions in `service.py`. There is no
second copy of the ordering logic for any client, so a guardrail fixed in
one place is fixed everywhere.

### 18.1 Routes — `backend/app/main.py`

Every route is a thin shell: check the token with `_auth`, call one
function in `service.py` or the runtime, return its result. No ordering
logic lives here.

| Function | Route | What it does | Calls next |
| --- | --- | --- | --- |
| `_lifespan` | app startup | Starts the MCP session manager inside the same process | the mounted MCP app from `mcp-server/server.py` |
| `_auth` | helper, no route | Turns the `Authorization: Bearer …` header into a user profile, or raises 401 | `Store.user_for_token` |
| `health` | `GET /health` | Catalog counts plus whether agent, voice and LangSmith keys are configured | `harness.langsmith_configured` |
| `signup` | `POST /api/auth/signup` | Creates the account and returns a token | `auth.signup`, then `Store.create_user` |
| `login` | `POST /api/auth/login` | Checks the password, rotates the token | `auth.login` |
| `logout` | `POST /api/auth/logout` | Revokes the current token | `Store.revoke_token` |
| `profile` / `update_profile` | `GET`/`PUT /api/profile` | Reads or saves diet, allergens, budget, city | `Store.update_profile` |
| `budget_override` | `POST /api/profile/budget-override` | The one user-only way past the budget cap, for 10 minutes | `Store.set_budget_override` |
| `order_restrictions` | `PUT /api/order-restrictions` | Saves per-order diet/allergens stated in chat | `Store.set_order_restrictions` |
| `mcp_token_status` / `mcp_token_create` / `mcp_token_revoke` | `/api/mcp-token` | Shows, creates or revokes the token the Connection page hands to external AI clients | `Store.has_mcp_token` / `create_mcp_token` / `revoke_mcp_token` |
| `eval_token` | `POST /api/eval/token` | Mints a fresh user from a taste profile so evaluators can use MCP without signup | `Store.create_user` |
| `restaurants` | `GET /api/restaurants` | REST search, same code path as the MCP search tool | `service.search_restaurants` |
| `menu` | `GET /api/restaurants/{id}/menu` | One restaurant's menu with per-dish eligibility | `service.get_menu` |
| `cart_add` / `cart` | `POST /api/cart/add`, `GET /api/cart` | Manual cart edits from the UI | `service.add_to_cart` / `service.view_cart` |
| `preview` | `POST /api/orders/preview` | Prices the cart, returns a confirmation id | `service.preview_order` |
| `place` | `POST /api/orders/place` | Places the order from a confirmation id | `service.place_order` |
| `orders` / `latest_order` / `status` / `cancel` | `/api/orders…` | Order history, latest order, status, cancel | `service.list_orders` / `latest_order` / `order_status` / `cancel_order` |
| `track_order` | `GET /api/orders/{id}/track` | Server-sent events stream of status changes for the tracking timeline | `service.order_status` in a loop |
| `addresses` / `create_address` / `confirm_address` / `update_address` | `/api/addresses…` | Saved delivery addresses and their confirmation | `Store.list_addresses` / `create_address` / `confirm_address` / `update_address` |
| `genie_chat` | `POST /api/genie/chat` | One chat turn, plain request/response | `GenieRuntime.chat` |
| `genie_chat_stream` | `POST /api/genie/chat/stream` | Same turn as a stream: status events first, then the final reply | `GenieRuntime.chat` with an `emit` callback |
| `genie_approve` | `POST /api/genie/approve` | The UI approve button. Refuses early if address or payment is missing | `GenieRuntime.approve` |
| `voice_transcribe` | `POST /api/voice/transcribe` | Sends recorded audio to Groq Whisper, returns text for the user to review | `_groq_transcribe` |
| `list_chats` / `save_chat` / `delete_chat` | `/api/chats…` | Saved chat history per user | `Store.list_chats` / `save_chat` / `delete_chat` |
| `create_group` / `view_group` / `add_to_group` / `checkout_group` | `/api/groups…` | Group order link, members' picks, host checkout | the matching `service.*_group` functions |
| `metrics` | `GET /api/metrics` | Catalog size, model, guardrail list, trace and query-learning summaries | `harness.trace_summary`, `query_learning.metrics` |
| `home` / `logo` / `food_image` | `/`, `/logo-128.webp`, `/food/small/{name}` | Serves the web app and its images | files under `genie-web/` and `data/` |
| `_rate_limit` | helper | Caps login/signup attempts per key | used by `login` and `signup` |
| `_agent_error` | helper | Turns a failed agent turn into a safe user message, secrets redacted in the log line | used by `genie_chat` and `genie_chat_stream` |

### 18.2 Identity — `auth.py` and the `Store` class in `service.py`

`Store` is created once at import time. Its constructor builds the engine
and seeds the catalog, so every module that imports `service.store` shares
one database connection pool and one in-memory copy of the restaurants
and dishes.

| Function | What it does | Called by | Calls next |
| --- | --- | --- | --- |
| `auth.signup` | Hashes the password with Argon2id, creates user + account | `main.signup` | `Store.create_user` |
| `auth.login` | Verifies the password (against a dummy hash if the email is unknown, so timing leaks nothing), rotates the token | `main.login` | `auth.token_hash`, writes `db.users` |
| `auth.token_hash` | SHA-256 of a token; only the hash is ever stored | `auth.login`, `Store` methods | — |
| `Store.__init__` | Opens the DB, seeds the catalog, loads restaurants/dishes into memory | import of `service.py` | `db.make_engine`, `seed.build_seed`, `db.initialize` |
| `Store.create_user` | New user row, empty cart, optional account row, returns the raw token once | `auth.signup`, `main.eval_token` | `Profile` validation in `profiles.py` |
| `Store.user_for_token` | The single identity check for REST, MCP and chat. Accepts the login token or the MCP token, applies per-order restrictions over the saved profile | `main._auth`, `TwiggyTokenVerifier.verify_token`, `GenieRuntime.chat` | reads `db.users` |
| `Store.create_mcp_token` / `revoke_mcp_token` / `has_mcp_token` | Manages the separate long-lived MCP token shown on the Connection page | `main.mcp_token_*` routes | writes `db.users.mcp_token_hash` |
| `Store.revoke_token` | Logout: kills the login token | `main.logout` | writes `db.users` |
| `Store.update_profile` / `set_city` | Saves taste profile or just the city (city corrections in chat use `set_city`) | `main.update_profile`, `GenieRuntime.chat` | writes `db.users.profile` |
| `Store.set_budget_override` | Opens the 10-minute budget override window | `main.budget_override` | writes `db.users.budget_override_until` |
| `Store.set_order_restrictions` | Stores restrictions stated for this order only ("mere dost ke liye hai, peanut allergy hai") | `main.order_restrictions`, `GenieRuntime.chat` | writes into the profile JSON |
| `Store.list_addresses` / `create_address` / `confirm_address` / `update_address` / `address_for` | Saved addresses; `create_address` cleans and validates what the user typed | address routes, `GenieRuntime.approve` (`address_for`) | `address_chat.clean_address`, `address_chat.is_intent_sentence` |
| `Store.list_chats` / `save_chat` / `delete_chat` | Chat history rows, capped and sanitised on save | chat routes, `GenieRuntime.chat` | `db.chat_sessions` |
| `Store.transaction` | Row-locked cart access so two clients cannot edit one cart at the same time | `add_to_cart`, `preview_order`, `place_order`, group checkout | `db.carts` with `FOR UPDATE` on Postgres |
| `Store.orders_for` / `profile_by_id` / `set_group_owners` | Small lookups: a user's orders, a profile by id, group member ownership | service commerce and group functions | `db.orders`, `db.users` |

### 18.3 The deterministic router — top half of `service.py`

`classify_intent` is the front door of every chat message. It is plain
pattern code, no LLM, and it leans on a set of small detector functions.
Each detector answers one narrow question about the message.

| Function | What it does | Called by | Calls next |
| --- | --- | --- | --- |
| `classify_intent` | Labels a message: search, order, address, correction, greeting, unclear, and so on | `GenieRuntime.chat`, `validate_llm_intent` | the detectors below, `address_chat.is_address_message` |
| `conversational_reply` | Ready replies for greetings, thanks, small talk | `GenieRuntime.chat` before routing | `_conversational_kind`, `_chat_text` |
| `parse_order_restrictions` | Pulls "for my friend, peanut allergy" style restrictions out of a message | `GenieRuntime.chat` | — |
| `dish_mention` / `dish_availability` | Finds a named dish in the message; checks whether it exists in the catalog at all | `GenieRuntime.chat`, `classify_intent` | catalog in `Store` |
| `city_in_message` / `city_correction` / `city_command` / `order_in_city` / `canonical_city` | Detects which city a message means, including corrections like "nahi, Pune mein" | `classify_intent`, `GenieRuntime.chat` | — |
| `budget_from_message` / `calorie_cap_from_message` / `cheapest_intent` | Extracts "under ₹300", "under 400 calories", "sabse sasta" | `classify_intent`, `GenieRuntime.chat` | — |
| `category_of` / `modifier_only` / `negative_query` | Food category words, modifier-only follow-ups ("spicy wala"), and negations ("bina pyaaz", "no onion") | `classify_intent`, `GenieRuntime.chat` | — |
| `availability_question` / `location_followup` / `cities_with` | "Is X available?", location follow-ups, which cities have a dish | `classify_intent` | catalog in `Store` |
| `order_history_request` / `order_context_request` | "Mera last order?", "uska status?" style asks | `GenieRuntime.chat` | `list_orders`, `latest_order` |
| `unrelated_topic` / `unrelated_reply` | Spots off-topic asks (homework, weather) and answers politely without derailing | `GenieRuntime.chat` | — |
| `clarify_reply` | The rotating "samjha nahi, ek baar aur bolo" style clarifying question | `GenieRuntime.chat` | — |
| `general_reply` | Canned replies for known non-order kinds | `GenieRuntime.chat` | — |
| `validate_rewrite` | Safety check on an LLM-rewritten query: it must not invent a dish, drop a negation, or change city/budget/allergen words | `GenieRuntime._llm_improve`, `GenieRuntime.chat`, `query_learning.cache_lookup` | `_tokens`, `_word_grounded`, `_cities_mentioned`, `_edit_distance` |
| `validate_llm_intent` | Same idea for structured LLM intent output: only known kinds and grounded values pass | `GenieRuntime._llm_improve` | `classify_intent`, `address_chat.is_address_message` |

### 18.4 The commerce core — bottom half of `service.py`

These are the functions every client shares. The MCP tools, the REST
routes and the Genie agent all land here, which is why the guardrails
cannot be bypassed by switching clients.

| Function | What it does | Called by | Calls next |
| --- | --- | --- | --- |
| `search_restaurants` | Hard filters first (city, open, diet, allergen, budget), then ranking; unsafe matches come back as `blocked_matches` with the reason | MCP `search_restaurants` tool, `main.restaurants`, `GenieRuntime.chat` | `guardrails.check_dish_for_user`, `retrieval.rank`, `delivery_estimate`, `_public_restaurant`, `_public_dish` |
| `get_menu` | Full menu for one restaurant, each dish marked eligible or blocked with reason | MCP `get_menu` tool, `main.menu` | `guardrails.check_dish_for_user`, `guardrails.check_budget`, `delivery_estimate` |
| `add_to_cart` | Add / set quantity / remove / replace one line, guardrails re-checked, one restaurant per cart | MCP `add_to_cart` tool, `main.cart_add`, agent via MCP | `_check_items`, `_cart_lines`, `Store.transaction` |
| `view_cart` | Current cart with totals and calories | MCP `view_cart` tool, `main.cart`, `GenieRuntime.chat` | `_cart_lines` |
| `preview_order` | Re-validates the whole cart, resolves the address, mints a single-use 5-minute confirmation id bound to the exact cart snapshot | MCP `preview_order` tool, `main.preview`, `GenieRuntime.chat` | `_validate_cart`, `_resolve_address`, `_snapshot`, `view_cart` |
| `place_order` | The gate: confirmation id must match, address and payment required for MCP checkout, placed-order address locked after this | MCP `place_order` tool, `main.place`, `place_via_mcp` | `_validate_cart`, `_resolve_address`, `_check_items`, `_order_response` |
| `order_status` | Status, ETA and tracking fields for one order | MCP `order_status` tool, `main.status`, `main.track_order`, `GenieRuntime.approve` | `_status`, `delivery_partner`, `_order_response` |
| `list_orders` / `latest_order` / `cancel_order` | History, most recent order, cancellation | order routes, `GenieRuntime.chat` | `_order_response`, `db.orders` |
| `attach_delivery_address` | Attaches an address only before placement; after placement it refuses, that lock is a guardrail | tests today; the live flow snapshots the address inside `place_order` | `db.orders`, `address_chat.clean_address` via `_order_response` |
| `create_group` / `view_group` / `add_to_group` / `checkout_group` | Group link, member picks checked against each member's own profile, host checkout re-checks everyone | group routes | `_group_view`, `guardrails.check_dish_for_user`, `Store.transaction` |
| `_check_items` | Runs every cart line through the dish guardrail for the right person (host or member) plus the budget check | `add_to_cart`, `place_order`, `_validate_cart` | `guardrails.check_dish_for_user`, `guardrails.check_budget` |
| `_validate_cart` | Cart still matches the catalog and passes `_check_items` at preview/place time | `preview_order`, `place_order` | `_catalog`, `_check_items` |
| `_resolve_address` | Picks the delivery address: saved id, inline address from an MCP client, or none | `preview_order`, `place_order` | `Store.address_for`, `address_chat.clean_address` |
| `_cart_lines` / `_snapshot` | Shapes cart rows into priced lines; freezes the exact cart a confirmation id refers to | cart, preview and place functions | — |
| `_catalog` / `_joined_columns` / `_split_joined` | Loads dish + restaurant rows for cart lines, optionally row-locked | `_validate_cart`, `add_to_cart` | `db.dishes`, `db.restaurants` |
| `delivery_estimate` / `haversine_km` / `travel_minutes` / `eta_minutes` | Distance and ETA from the user's location or the city centre | `search_restaurants`, `get_menu`, `_order_response` | `_origin`, `_distance`, `_valid_coords` |
| `_public_restaurant` / `_public_dish` / `dish_calories` | The safe public shape of catalog rows; menu description text is stripped here so planted prompt injections never reach a model | `search_restaurants`, `get_menu` | — |
| `delivery_partner` / `_status` / `_order_response` | Simulated rider and status timeline, shaped for the UI and MCP output | `order_status`, `place_order`, `list_orders` | `address_chat.clean_address` |

### 18.5 Guardrails, retrieval, address parsing

| Function | File | What it does | Called by | Calls next |
| --- | --- | --- | --- | --- |
| `check_dish_for_user` | `guardrails.py` | Closed restaurant, allergen (unknown allergen data fails closed), then diet. Returns the exact human reason | `search_restaurants`, `get_menu`, `_check_items`, `add_to_group` | `diet_allows`, `profiles.normalize_allergen` |
| `diet_allows` | `guardrails.py` | Veg / egg / non-veg / Jain rule for one dish | `check_dish_for_user` | — |
| `check_budget` | `guardrails.py` | Hard budget cap unless the user opened the override window | `get_menu`, `_check_items` | — |
| `rank` | `retrieval.py` | Entry point: keyword ranking today, hybrid only when `RAG_MODE` and an embedding index exist | `search_restaurants` | `keyword_rank`, `postgres_keyword_rank`, `postgres_vector_rank`, `reciprocal_rank_fusion` |
| `keyword_rank` / `synonym_targets` / `tokens` / `document` | `retrieval.py` | Synonym-aware keyword scoring ("meetha" finds desserts, "chicken biryani" finds Hyderabadi Chicken Biryani) | `rank`, `search_restaurants` (fallback pass) | — |
| `postgres_keyword_rank` | `retrieval.py` | Postgres full-text ranking when running on Postgres | `rank` | `_ids_query` |
| `embed_texts` / `encode` / `embedding_client` | `retrieval.py` | Gemini embedding calls for the optional dense index | `postgres_vector_rank`, `scripts/generate_embeddings.py` | Gemini API |
| `ensure_embeddings_table` / `vector_literal` / `postgres_vector_rank` | `retrieval.py` | pgvector storage and nearest-neighbour ranking; built but off in production | `rank`, embedding script | `encode` |
| `fingerprint` / `reciprocal_rank_fusion` | `retrieval.py` | Cache fingerprint; merges keyword and vector rankings | `rank` | — |
| `is_address_message` / `address_like` / `is_intent_sentence` | `address_chat.py` | Decides whether a chat message is an address or a food ask, so addresses never get rewritten by the LLM | `classify_intent`, `validate_llm_intent`, `GenieRuntime.chat`, `Store.create_address` | — |
| `parse_address` | `address_chat.py` | Deterministic address parser: name, phone, house, landmark, city, pincode | `GenieRuntime.chat` | `_extract_name`, `_address_line`, `_clean_name`, `_finish` |
| `llm_extract` | `address_chat.py` | LLM fallback only when the parser cannot finish the address | `GenieRuntime.chat` | `merge_fields` merges its output with the parsed fields |
| `merge_fields` / `clean_address` | `address_chat.py` | Merges partial address fields; normalises an address dict for storage and display | `GenieRuntime.chat`, `Store` address methods, `_order_response`, `_resolve_address` | `_title_line` |
| `is_address_confirmation` | `address_chat.py` | "Haan yehi address hai" style confirmations | address confirmation handling | — |

### 18.6 Query learning and harness

| Function | File | What it does | Called by | Calls next |
| --- | --- | --- | --- | --- |
| `apply_mappings` | `query_learning.py` | Applies already-promoted typo fixes before any LLM is considered | `GenieRuntime.chat` | `promoted_mappings` |
| `cache_lookup` | `query_learning.py` | A previously validated rewrite for the same unclear query, zero LLM calls | `GenieRuntime.chat` | `normalize_query`, `strip_pii`, `service.validate_rewrite` |
| `record_improvement` | `query_learning.py` | Stores a validated rewrite (PII stripped) and mines typo pairs from it | `GenieRuntime.chat` | `strip_pii`, `mine_pairs` |
| `record_outcome` | `query_learning.py` | Marks whether an improvement led to a search, a clarify, or a placed order | `GenieRuntime.chat`, `GenieRuntime.approve` | promotion check inside the module |
| `mine_pairs` / `promoted_mappings` / `remove_mapping` | `query_learning.py` | Extracts typo→word pairs; a pair is promoted to the deterministic dictionary only after 3+ successes at 80%+ and no collision with dish or guardrail words | `record_improvement`, `apply_mappings` | `_apply_promoted`, `_vocabulary` |
| `strip_pii` / `normalize_query` | `query_learning.py` | Removes phone, pincode, email, house number and name before anything is stored | `cache_lookup`, `record_improvement` | — |
| `bump_counter` / `metrics` / `invalidate_cache` | `query_learning.py` | Counters for unclear turns and clarifies; summary for `/api/metrics`; cache invalidation | `GenieRuntime.chat`, `main.metrics` | `db.query_counters` |
| `record_trace` | `harness.py` | One trace row per agent run: intent source, provider, latency, tokens, tools, guardrail outcome. No message text | `GenieRuntime.chat` after every turn | `_otel_span`, `db.run_traces` |
| `trace_summary` | `harness.py` | Aggregates traces for `/api/metrics` | `main.metrics` | `db.run_traces` |
| `consolidate_if_needed` | `harness.py` | Distils durable taste facts ("likes spicy food") from recent chats with a small model | `GenieRuntime.chat` in the background | `_distill`, `db.semantic_facts` |
| `semantic_facts_for` | `harness.py` | Reads those facts back for the agent's system prompt; explicit profile settings always win | `GenieRuntime.chat` | `db.semantic_facts` |
| `configure_langsmith` / `langsmith_configured` | `harness.py` | Optional LangSmith tracing, on only when its key is set | `main.py` at import, `main.health` | environment only |

### 18.7 The Genie agent — `langgraph_agent.py` and `langgraph_runtime.py`

`GenieRuntime.chat` is the conductor. Most turns finish inside it with
deterministic code; only open-ended turns reach the LangGraph agent, and
the agent reaches the commerce core through MCP like everyone else.

| Function | File | What it does | Called by | Calls next |
| --- | --- | --- | --- | --- |
| `GenieRuntime.chat` | `langgraph_runtime.py` | One full chat turn: restrictions, conversational replies, routing, unclear-query improvement, address handling, agent fallback, trace | `main.genie_chat`, `main.genie_chat_stream` | almost everything in 18.3–18.6, `run_langgraph_turn`, `harness.record_trace` |
| `GenieRuntime._llm_improve` | `langgraph_runtime.py` | Asks a light model (Groq first, Gemini fallback via `_intent_factories`) to rewrite an unclear query or label its intent | `GenieRuntime.chat` | `service.validate_rewrite`, `service.validate_llm_intent` |
| `GenieRuntime._llm_intent` | `langgraph_runtime.py` | Intent-only variant of the improvement call | `GenieRuntime.chat` | `_llm_improve` |
| `GenieRuntime.approve` | `langgraph_runtime.py` | UI approval: checks the saved confirmed address, consumes the armed preview once, places via MCP | `main.genie_approve` | `Store.address_for`, `GenieState.consume`, `place_via_mcp`, `service.order_status`, `GenieState.remember` |
| `GenieRuntime.lock` / `delete_chat_context` | `langgraph_runtime.py` | Per-user turn lock so two messages cannot interleave; clears context on chat delete | `chat`, `approve`, chat delete route | — |
| `run_langgraph_turn` | `langgraph_runtime.py` | Runs the agent graph for one open-ended turn, with one Groq retry on Gemini rate limit if no cart change happened | `GenieRuntime.chat` | `_run_once`, `is_rate_limit_error` |
| `_run_once` | `langgraph_runtime.py` | Builds tools + model + graph, streams the turn, collects tool results into a `TurnResult` | `run_langgraph_turn` | `get_mcp_tools`, `build_model`, `build_graph`, `tool_payload` |
| `place_via_mcp` | `langgraph_runtime.py` | Places the approved order through a real MCP client call, not a shortcut | `GenieRuntime.approve` | `connection_settings`, MCP `place_order` tool, `mcp_contract.validate_output` |
| `tool_payload` / `detect_language` | `langgraph_runtime.py` | Shapes tool output for the reply; Hinglish detection so replies match the user's language | `_run_once`, `GenieRuntime.chat` | `parse_tool_content` |
| `get_mcp_tools` | `langgraph_agent.py` | Connects to our own MCP server with the user's token and loads the tools, minus `place_order` | `_run_once` | `connection_settings`, `wrap_agent_tools` |
| `wrap_agent_tools` | `langgraph_agent.py` | Trims tool output before the model sees it and caches repeat calls within a turn | `get_mcp_tools` | `trim_for_model`, `parse_tool_content` |
| `trim_for_model` / `_short_dish` / `parse_tool_content` | `langgraph_agent.py` | Keeps dish data small and injection-free for the model | `wrap_agent_tools`, `tool_payload` | — |
| `build_graph` / `route_after_agent` / `_trim_history` | `langgraph_agent.py` | The LangGraph loop: model → tools → model, history capped | `_run_once` | `system_prompt` |
| `build_model` / `fallback_model` / `system_prompt` | `langgraph_agent.py` | Gemini model (Groq for fallback), prompt with semantic memory facts | `_run_once`, `GenieRuntime._intent_factories` | `harness.semantic_facts_for` feeds the prompt |
| `connection_settings` | `langgraph_agent.py` | MCP URL + auth header for the in-process server | `get_mcp_tools`, `place_via_mcp` | — |
| `discover_tools` / `question_only` | `langgraph_agent.py` | Lists live MCP tools for checks; detects pure questions that must not mutate the cart | tests and the module's own main guard; `wrap_agent_tools` | MCP client |

### 18.8 MCP server and contract — `mcp-server/server.py`, `mcp_contract.py`

Each tool is three lines of wiring: resolve the user, call the service
function, validate the output shape. The intelligence and the guardrails
all sit below this layer.

| Function | What it does | Called by | Calls next |
| --- | --- | --- | --- |
| `TwiggyTokenVerifier.verify_token` | Authenticates the bearer token on every MCP connection | FastMCP, before any tool | `Store.user_for_token` |
| `_user` | Re-resolves the profile for this exact tool call and checks it matches the token's owner, so one user can never touch another's cart | all seven tools | `Store.user_for_token` |
| `_result` | Wraps service output after schema validation | all seven tools | `mcp_contract.validate_output` |
| `search_restaurants` (tool) | Dish/restaurant search with hard filters | external AI clients, Genie agent | `service.search_restaurants` |
| `get_menu` (tool) | Menu with eligibility per dish | external AI clients, Genie agent | `service.get_menu` |
| `add_to_cart` (tool) | Add / set / remove / replace a cart line | external AI clients, Genie agent | `service.add_to_cart` |
| `view_cart` (tool) | Cart and total | external AI clients, Genie agent | `service.view_cart` |
| `preview_order` (tool) | Prices the cart, accepts a saved or inline address, returns the confirmation id | external AI clients, Genie agent | `_address_arg`, `service.preview_order` |
| `place_order` (tool) | Places the order; address and payment gate enforced in `service.place_order`. The Genie agent never receives this tool | external AI clients, `place_via_mcp` | `_address_arg`, `service.place_order` |
| `order_status` (tool) | Status and ETA | external AI clients, Genie agent | `service.order_status` |
| `output_schema` / `validate_output` (`mcp_contract.py`) | Typed output schemas per tool; every result is validated before it leaves | tool decorators, `_result`, `place_via_mcp`, `GenieRuntime.approve` | the `TypedDict` shapes in the same file |

### 18.9 Data layer — `db.py`, `seed.py`, `profiles.py`, `genie_state.py`

| Function | What it does | Called by | Calls next |
| --- | --- | --- | --- |
| `db.make_engine` | Postgres in production (`DATABASE_URL`), SQLite locally, same code | `Store.__init__` | SQLAlchemy engine |
| `db.initialize` | Creates tables and seeds restaurants/dishes if empty | `Store.__init__` | `db.restaurants`, `db.dishes` tables |
| `seed.build_seed` | Reads `data/*.json`, validates every row with the `Restaurant`/`Dish` models, returns seed rows | `Store.__init__` | data files |
| `Profile` / `normalize_allergen` (`profiles.py`) | The taste profile shape (diet, allergens, budget, city) and allergen name normalisation | `Store.create_user`, `main.eval_token`, `guardrails.check_dish_for_user` | — |
| `GenieState.arm` / `consume` | Stores the preview the UI is about to approve; `consume` claims it atomically once, so a double-tap cannot place two orders | `GenieRuntime.chat` (arm), `GenieRuntime.approve` (consume) | `db.genie_approvals` |
| `GenieState.remember` / `recall` / `clear` | Last order receipt memory for "wahi dobara order kar do"; cleared with the chat | `GenieRuntime.approve`, `GenieRuntime.chat` | `db.genie_memory` |

The tables in `db.py` mirror the functions above: `restaurants` and
`dishes` (catalog), `users` and `accounts` (identity), `carts`,
`confirmations`, `orders`, `addresses` (commerce), `group_orders` and
`group_items`, `chat_sessions`, `genie_approvals` and `genie_memory`
(agent state), and `run_traces`, `semantic_facts`,
`query_improvements`, `query_learning_log`, `learned_mappings`,
`query_counters` (harness and learning).

### 18.10 Frontend — `genie-web/index.html`

One file, no build step. The functions that matter for the flow:

| Function | What it does | Calls next |
| --- | --- | --- |
| `api` | The one fetch wrapper: adds the token, handles 401 by returning to login | every `/api/…` route |
| `handleUserText` | A sent message: renders it, decides chat vs address vs order action | `streamChat`, `isAddressText`, `classifyIntent` (a small local mirror for instant UI reactions only; the server still decides) |
| `streamChat` / `streamAndRender` | Opens the SSE stream, shows status lines, renders the final reply with dish cards | `POST /api/genie/chat/stream`, `addMsg`, `renderSuggestionGallery` |
| `addMsg` / `addHTML` / `markdownLite` / `safeText` | Renders messages safely, light markdown, no raw HTML from model text | DOM |
| `orderDish` / `adoptCartAsPlate` / `syncPlateToCart` / `refreshCart` / `refreshHeader` | Dish card order button, cart plate in the header kept in sync with the server cart | `api` cart routes, `showReviewFromCart` |
| `showReview` / `showReviewFromCart` / `reviewPlate` | The review sheet: items, address, payment choice | `renderAddressReview`, `placeOrder` |
| `placeOrder` | Approve button: sends confirmation id + address + payment, never places silently | `POST /api/genie/approve`, `showTracking` |
| `showTracking` / `refreshLatestOrder` | Tracking timeline from the SSE status stream | `GET /api/orders/{id}/track` |
| `loadAddresses` / `addressBlock` / `renderAddressReview` | Saved addresses, add/confirm address UI | address routes |
| `openConnection` / `mcpCommands` | Connection page: MCP token and copy-paste setup commands for Claude Code, Codex, Hermes | `/api/mcp-token` routes |
| `voiceFallback` / `voiceStop` | Mic recording, sends audio for transcription, puts the transcript in the chat box for review | `POST /api/voice/transcribe` |
| `renderGroupPanel` / `renderGroup` / `clearGroup` | Group order panel and member picks | group routes |
| `loadChats` / `loadChat` / `saveCurrentChat` / `newChat` / `deleteChat` | Chat history sidebar; dish cards survive a chat switch for 10 minutes | chat routes |
| `renderOrders` / `reorderLast` / `renderProfile` / `openPrefs` | Order history, reorder, taste profile editing | order and profile routes |
| `ensureToken` / `enterChat` / `setAuthMode` / `logout` | Login/signup screens and session start | auth routes |
| `requestLocation` / `locParams` / `haversineKm` / `etaFrom` | Browser location for distance/ETA on cards, sent with search and chat calls | passed into `api` calls |
| `toast` / `setStatus` / `showSkeleton` | Small feedback: toasts, status line, loading skeletons | DOM |

## 19. Function call-flow diagrams

### 19.1 One chat message, function by function

```mermaid
flowchart TB
    FE["genie-web: handleUserText -> streamChat"]
    ROUTE["main.genie_chat_stream<br/>_auth -> Store.user_for_token"]
    CHAT["GenieRuntime.chat"]
    RESTRICT["service.parse_order_restrictions<br/>Store.set_order_restrictions"]
    CONV["service.conversational_reply<br/>greeting / small talk ends here"]
    CLASSIFY["service.classify_intent<br/>city, budget, dish, negation detectors"]
    ADDR["address_chat.parse_address<br/>llm_extract only if parser is stuck"]
    LEARN["query_learning.apply_mappings<br/>query_learning.cache_lookup"]
    IMPROVE["GenieRuntime._llm_improve<br/>service.validate_rewrite<br/>service.validate_llm_intent"]
    SEARCH["service.search_restaurants<br/>guardrails.check_dish_for_user<br/>retrieval.rank"]
    AGENT["run_langgraph_turn -> _run_once<br/>get_mcp_tools -> build_graph"]
    TOOLS["MCP tools, 6 of 7<br/>never place_order"]
    CORE["service commerce core<br/>add_to_cart / preview_order<br/>_check_items -> guardrails"]
    DB[("db.py tables<br/>carts, confirmations, orders")]
    TRACE["harness.record_trace<br/>query_learning.record_outcome"]
    REPLY["streamed reply + dish cards<br/>streamAndRender"]

    FE --> ROUTE --> CHAT
    CHAT --> RESTRICT --> CONV
    CONV -->|not small talk| CLASSIFY
    CLASSIFY -->|address message| ADDR
    CLASSIFY -->|clear food ask| SEARCH
    CLASSIFY -->|unclear| LEARN
    LEARN -->|known fix| CLASSIFY
    LEARN -->|still unclear| IMPROVE
    IMPROVE -->|validated rewrite| CLASSIFY
    CLASSIFY -->|open-ended turn| AGENT
    AGENT --> TOOLS --> CORE
    SEARCH --> CORE
    CORE --> DB
    CHAT --> TRACE
    DB --> REPLY
    ADDR --> REPLY
```

Read it top to bottom and notice where the LLM sits: only in
`_llm_improve` for genuinely unclear messages, and in the agent for
open-ended turns. A clear message like "paneer butter masala under 300"
goes route → `classify_intent` → `search_restaurants` and never touches a
model.

### 19.2 One MCP tool call

```mermaid
flowchart TB
    CLIENT["Claude Code / Codex / Hermes<br/>or the Genie agent itself"]
    VERIFY["TwiggyTokenVerifier.verify_token<br/>Store.user_for_token"]
    TOOL["tool in mcp-server/server.py<br/>_user re-resolves the profile"]
    SVC["service function<br/>search / menu / cart / preview / place / status"]
    GUARD["guardrails.check_dish_for_user<br/>guardrails.check_budget<br/>confirmation + address + payment gate"]
    DB[("db.py tables")]
    OUT["_result -> mcp_contract.validate_output<br/>typed result back to the client"]

    CLIENT -->|bearer token| VERIFY --> TOOL --> SVC
    SVC --> GUARD
    GUARD -->|allowed| DB
    GUARD -->|blocked, exact reason| OUT
    DB --> OUT --> CLIENT
```

The important part: identity is resolved twice, once at connect time in
`verify_token` and again inside every tool via `_user`, and the guardrails
run inside the service function, below the tool layer. A client cannot
talk its way past them because there is no path from a tool to the
database that skips `service.py`.

### 19.3 Auth and tokens

```mermaid
flowchart LR
    SIGNUP["main.signup -> auth.signup<br/>Argon2id hash"]
    CREATE["Store.create_user<br/>user + cart + account rows"]
    LOGIN["main.login -> auth.login<br/>verify, rotate token"]
    HASH["only SHA-256 hashes stored<br/>db.users.token_hash / mcp_token_hash"]
    REST["REST routes<br/>main._auth"]
    MCPTOK["Connection page<br/>Store.create_mcp_token"]
    MCP["MCP tools<br/>verify_token + _user"]
    EVAL["main.eval_token<br/>fresh user from a profile"]

    SIGNUP --> CREATE --> HASH
    LOGIN --> HASH
    EVAL --> CREATE
    HASH --> REST
    MCPTOK --> HASH
    HASH --> MCP
```

Three ways in, one identity check: the login token for the web app, the
separate MCP token for external AI clients, and the eval token for
judges. All three resolve through `Store.user_for_token`, so per-order
restrictions and budget override apply the same way everywhere.

## 20. One order, function by function

A concrete run: the user types "paneer butter masala under 300" in Genie,
picks a dish, gives an address, and approves.

1. `handleUserText` in `genie-web/index.html` renders the message and
   calls `streamChat`, which posts to `/api/genie/chat/stream`.
2. `main.genie_chat_stream` runs `_auth`, which calls
   `Store.user_for_token`. The profile comes back with diet, allergens,
   budget and city, plus any per-order restrictions.
3. `GenieRuntime.chat` takes the per-user lock, then
   `service.parse_order_restrictions` checks whether this order is for
   someone else. It is not, so nothing changes.
4. `service.conversational_reply` returns nothing; this is not small
   talk. `service.classify_intent` labels it a search and extracts the
   budget with `budget_from_message`. Clear message, zero LLM calls.
5. `service.search_restaurants` filters the catalog: open restaurants,
   the user's city, then `guardrails.check_dish_for_user` on every
   candidate dish and the ₹300 cap. Survivors are ranked by
   `retrieval.rank`; blocked matches are kept aside with their reasons.
6. Dish cards stream back through `streamAndRender`. The user taps order
   on one card; `orderDish` calls the cart route, `main.cart_add` calls
   `service.add_to_cart`, which re-runs `_check_items` (dish guardrail +
   `check_budget`) inside `Store.transaction` before writing the cart.
7. The user types their address in chat. `classify_intent` sees an
   address message via `address_chat.is_address_message`, so it is never
   sent to the LLM rewriter. `address_chat.parse_address` pulls out name,
   phone, house, landmark and city; `Store.create_address` cleans it with
   `address_chat.clean_address` and saves it unconfirmed.
8. Genie shows the address review; the user confirms.
   `Store.confirm_address` stamps `confirmed_at`. Without that stamp,
   approval later refuses.
9. `service.preview_order` re-validates the cart with `_validate_cart`,
   resolves the address with `_resolve_address`, freezes the cart with
   `_snapshot`, and mints the confirmation id. `GenieRuntime.chat` arms
   it with `GenieState.arm` so the UI approval can claim it exactly once.
10. The user picks cash on delivery and taps approve. `placeOrder` in the
    frontend posts to `/api/genie/approve`; `main.genie_approve` refuses
    early if address or payment is missing, then calls
    `GenieRuntime.approve`.
11. `approve` checks the saved address through `Store.address_for`,
    claims the preview with `GenieState.consume`, and calls
    `place_via_mcp`, which makes a real MCP `place_order` tool call.
12. Inside the tool, `_user` re-resolves the profile, then
    `service.place_order` runs the final gate: confirmation id matches
    the snapshot, address confirmed, payment present, `_check_items`
    passes one last time. The order row is written with the address
    snapshotted onto it; from here the address is locked.
13. `approve` enriches the result with `service.order_status`, remembers
    the receipt with `GenieState.remember`, and records the learning
    outcome with `query_learning.record_outcome`.
14. The frontend's `showTracking` opens `/api/orders/{id}/track`;
    `main.track_order` streams `service.order_status` changes until
    delivered. Back in the chat turn, `harness.record_trace` has already
    written the trace row for the whole run.

The same order from Claude Code skips steps 1–10 and enters at the MCP
tools in step 12's world: `verify_token`, `_user`, the seven tools, the
same `service.py` functions, the same guardrails. That is the whole
design in one sentence: many doors, one corridor.
