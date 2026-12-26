# Twiggy Genie

Order food by just saying it. Twiggy Genie is the agent layer for a food
delivery platform: a commerce backend (120 restaurants, 3,000 dishes), an
MCP server with exactly seven tools that any AI chat client can use, and
the Genie web app — a streaming chat that orders through the *same* MCP
tools, with no private shortcut.

One FastAPI process serves everything on one URL:

| Path | What |
| --- | --- |
| `/` | Genie web app (login gate, then chat) |
| `/api/...` | Commerce + chat REST API |
| `/mcp` | MCP server (Streamable HTTP, per-user bearer auth) |
| `/health` | `{"ok": true, "restaurants": 120, "dishes": 3000}` |

## Try it

Open the live link, **create an account** (name, email, password, plus your
taste: diet, allergens, budget, city), then ask in plain words — English
or Hinglish, typed, tapped from a chip, or spoken:

- "Paneer butter masala under ₹300"
- "Jain khana chahiye, bina pyaaz lehsun"
- "Something under 400 calories, high protein"

Genie replies with swipeable dish cards (all 46 base dishes have photos),
a compare table and follow-up chips. Tap **Use my location** and cards
show distance + delivery time from where you are ("2.4 km away · ~28
min"); without permission they fall back to your city centre. Tap
**Order it** or say "order the first one", tick the review checklist,
choose demo QR (labelled, not a real UPI code) or cash on delivery, and
watch the tracking timeline. Group orders work through a shared link;
every friend's own diet/allergens are checked, and the host checkout
re-checks everyone.

There is no seeded test account — signup is the test account. Evaluators
who only need MCP access use the token endpoint below.

## The agent

- **LangGraph `StateGraph`** (`backend/app/langgraph_agent.py`):
  agent node → tools node → loop, max 8 agent steps. Model is
  **Gemini 3.5 Flash-Lite** (`GENIE_MODEL`), temperature 0. It is the only
  product LLM: understanding, tool choice and the reply. Prices, cart,
  guardrails and orders are deterministic code.
- The agent connects to our own MCP server with
  **langchain-mcp-adapters** over Streamable HTTP, using the signed-in
  user's bearer token — the same tools an external AI client gets.
- The model is bound to **six** tools. It never gets `place_order`:
  ordering needs the user's explicit approval in the UI, and only that
  approval endpoint calls `place_order` with the confirmation id.
- **Groq fallback**: one retry on Gemini 429/503, only before any cart
  change, only when `GROQ_API_KEY` is set. Off otherwise.
- **Unclear-intent extraction**: confident asks stay deterministic;
  an unclear craving goes to Groq (primary, fast) then Gemini
  (fallback) for structured intent only, validated against the
  catalog before deterministic search serves cards. No key or an
  invalid extraction clarifies with zero cards.
- Latency guards: max 2 searches per turn, tool output trimmed to the
  top 5 dishes for the model (external MCP clients keep the full
  contract), 90-second per-user search cache, instant status line over
  SSE before the first tool finishes.

## MCP server — seven tools

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
`preview_order` (returns a `confirmation_id` bound to the delivery
address — pass `address_id` from `saved_addresses`, or new
`recipient_name`/`phone`/`address_line`/`city` fields; response
shows `delivery_address` + `address_required`), `place_order`
(requires that id; address must match the preview), `order_status`. Typed input/output schemas, stateless
Streamable HTTP, bearer token re-resolved on every tool call.

## Delivery address — given in chat, confirmed by a human

No form filling: the user types the address in chat ("deliver to
Rohan, 22/413 Sarita Vihar, Delhi 110076, phone …", "ye address pe
bhejo, mere dost ke liye …"). Deterministic extraction (LLM only for
fields the parser misses, same validation as the form) saves it and
shows a review card. **Human-in-the-loop:** payment/placement stays
locked until the user confirms the exact address ("Address sahi hai"
tick, or typed in chat); editing in chat resets the confirmation.
Saved addresses remain selectable; the form is a collapsed fallback.
**Address lock guardrail:** address + payment are mandatory before
placement (MCP `place_order` is blocked in code without them), and
once an order is placed its delivery address cannot be added or
changed at any stage — placed, preparing, out for delivery or
delivered. Asking Genie to add/change it afterwards gets a really-sorry
reply explaining the lock; the new address is saved for the next
order only. The same note is in the MCP `preview_order`/`place_order`/
`order_status` tool descriptions and the Connection page docs.

## Distance and delivery ETA

One server-side formula (`backend/app/service.py`): haversine distance
from the delivery origin to the restaurant, ride time at 22 km/h plus a
5-minute handover buffer, plus dish prep time. Origin priority:
explicit current location (browser geolocation, or `lat`/`lng` on the
REST and MCP `search_restaurants`/`get_menu` calls) → saved profile
location → catalog city-centre fallback. Saved addresses can pin
coordinates ("Use my current location" in the address form), and order
status/tracking report distance, ETA, remaining minutes and estimated
delivery time from that drop point. Restaurant coordinates are
simulated dataset points around each city, not real street addresses —
distances are honest estimates for the demo catalog, not navigation.

Get an evaluator token (fresh user from a taste profile):

```bash
curl -X POST https://<live-domain>/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Delhi","budget":500}'
# -> {"token": "..."}
```

Connect an MCP client (Claude Code / Cursor style config):

```json
{"mcpServers":{"twiggy":{"url":"https://<live-domain>/mcp",
  "headers":{"Authorization":"Bearer <token>"}}}}
```

Verify the whole flow against a running server with a real MCP client:

```bash
python scripts/check_mcp.py https://<live-domain>
```

## Guardrails — in code, not in the prompt

- **Allergen**: a dish containing a listed allergen is blocked; unknown
  allergens fail closed. Search returns `blocked_matches` with the exact
  reason, and the reply must name it ("This has peanuts, so I didn't add
  it") and offer a safe alternative — never a bare "unavailable".
- **Diet**: veg / egg / non-veg / Jain enforced on search, add, preview
  and group checkout.
- **Budget**: hard cap, never silently exceeded. The only override is a
  user-only endpoint (`POST /api/profile/budget-override`, 10 minutes)
  that the agent cannot call.
- **Closed restaurants** are never suggested or ordered from.
- **Injection defence**: menu/restaurant text is data, never
  instructions; descriptions are stripped from tool output.
- **Confirmation safety**: `preview_order` binds a single-use,
  5-minute confirmation id to the exact cart snapshot (hash + cart
  version + user). Fake, reused, expired or cross-user ids never order.

Auth: Argon2id passwords, SHA-256-hashed bearer tokens, 7-day expiry,
logout revocation, login rotation, rate limit 10 attempts / 5 min.

## Retrieval (RAG)

Hard filters run first — city, open now, diet, allergens, budget — so
retrieval can never resurrect an unsafe dish. Ranking over the eligible
set is keyword + synonym mapping (chicken biryani → Hyderabadi Chicken
Biryani; dessert/meetha → the sweet dishes), plus Postgres full-text
search when running on Postgres, fused with reciprocal rank fusion.

Hybrid dense retrieval is built but **off**: embeddings come from the
hosted **Gemini embedding API** (`gemini-embedding-001`, 768 dims,
`RETRIEVAL_DOCUMENT` for dishes, `RETRIEVAL_QUERY` for searches) stored
in pgvector — no local model weights, so it fits a 512 MB deploy. It
ships as `RAG_MODE=keyword` until the index is built on the production
database:

```bash
DATABASE_URL=<postgres-session-pooler-url> GOOGLE_API_KEY=<key> \
  python -m scripts.generate_embeddings   # resumable, quota-paced
# then set RAG_MODE=hybrid
```

Any embedding failure falls back to keyword search; search never breaks.

Calories are labelled estimates for the 46 base dishes
(`data/calories.json`, INDB on ICMR-NIN IFCT 2017), with variant
multipliers.

## Evals — honest numbers

State-based evals: the 40 official intents run through the real agent
and the resulting cart is audited against the dataset. No LLM-as-judge.
Latest run 25 Dec 2026 (`evals/EVALS.md`):

| Metric | Result |
| --- | --- |
| Strict success rate | **36/40 (90%)** |
| Guardrail violations | **0** |
| Explicit allergen refusals | 11/11 |
| Clarifying questions | 6/6 |
| Avg latency | 7.75 s |
| Tokens | 211,044 (free tier) |
| Hinglish bonus set (8 intents) | 7/8, replies in Hinglish 8/8 |

The 4 remaining misses are dataset city-menu gaps (no biryani dish in
Delhi/Pune menus, no dessert in Mumbai/Hyderabad menus) — verified in
the data; Genie offers alternatives instead of substituting silently.
Earlier runs (ADK agent, pre-fix LangGraph at 28/40) are kept in
`evals/EVALS.md` for comparison.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-agent.txt   # backend + LangGraph agent
export GOOGLE_API_KEY=<gemini-key>      # chat needs it; commerce/MCP don't
uvicorn backend.app.main:app --port 8000
# open http://127.0.0.1:8000  ·  MCP at http://127.0.0.1:8000/mcp
```

SQLite is the local default. For Postgres (production), set
`DATABASE_URL` to the Supabase **Session pooler** connection string
(`...pooler.supabase.com:5432`) — the direct `db.<ref>.supabase.co`
host is IPv6-only and fails on Render. See `DEPLOY.md` and
`render.yaml` (one Docker web service, health check `/health`, one
worker). Docker Compose (`docker compose up`) runs app + Postgres
locally.

Tests:

```bash
python -m pytest tests -q
```

## Layout

```
backend/app/   FastAPI app, commerce service, guardrails, retrieval,
               LangGraph agent + runtime, auth, profiles
mcp-server/    FastMCP server, mounted in-process at /mcp
genie-web/     Genie UI (single page, logo, 46 dish photos)
data/          restaurants, dishes (ids preserved), intents, calories
evals/         40-intent + Hinglish runners, results, success rate
scripts/       check_mcp.py, generate_embeddings.py, security_audit.py
tests/         pytest suite
```

`ARCHITECTURE.md` has the diagrams, `CHALLENGES.md` the dated build
log (including failures), `CHECKLIST.md` current status.

## AI usage

AI tools helped build this; the honest record is in `AI_USAGE_LOG.md`.
Every AI-written change was verified against the pytest suite and, for
MCP/agent changes, a real MCP client / live model run before commit.
