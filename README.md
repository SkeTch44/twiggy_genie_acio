# Twiggy Genie

[![CI](https://github.com/SkeTch44/twiggy_genie_acio/actions/workflows/ci.yml/badge.svg)](https://github.com/SkeTch44/twiggy_genie_acio/actions/workflows/ci.yml)

I built Twiggy Genie so you can order food by just saying what you want. It has a commerce backend with 120 restaurants and 3,000 dishes across 6 cities, an MCP server with seven tools that any AI chat client can use, and Genie, a chat web app. Genie orders through the same MCP tools everyone else gets. I did not give my own app a private shortcut, because then the MCP side would never get properly tested.

Live site: https://twiggy-genie-nxtq.onrender.com

It runs on free hosting, so the first load can take about 30 seconds while the service wakes up. After that it responds normally.

## Watch the demo (2 minutes)

[![Watch the Twiggy Genie demo video](docs/assets/demo-thumbnail.jpg)](https://raw.githubusercontent.com/SkeTch44/twiggy_genie_acio/main/docs/assets/demo-user-journey.mp4)

Click the image to play the video. It walks through both ways of ordering: chatting with Genie on the website, and asking another AI assistant to order over MCP.

## Two ways to order

### Way 1: chat with Genie

Open the live link and create an account with your name, email, password and taste (diet, allergens, budget, city). There is no seeded test account, signup is the test account. Then ask in plain words, in English or Hinglish, typed or spoken:

- "Paneer butter masala under ₹300"
- "Jain khana chahiye, bina pyaaz lehsun"
- "Something under 400 calories, high protein"
- "paneeer tikka chahiye" (typos are fine)

![Demo scene: dish cards with price, protein, distance and ETA](docs/assets/chat-dish-cards.jpg)

*Dish cards from the demo video. All 46 base dishes have photos, and if you share your location the cards also show distance and delivery time.*

Say "order the first one", check the cart, give your delivery address in the chat and confirm it. Then pay by demo QR (it is labelled as a demo, not a real UPI code) or cash on delivery, and watch the tracking timeline.

![Demo scene: order placed with tracking timeline](docs/assets/order-placed.jpg)

A few things worth trying:

- Hinglish: write in Hinglish and Genie replies in Hinglish.
- Voice: tap the mic and speak. The transcript (Groq Whisper) lands in the chat box so you can check it before sending. Voice never places an order by itself.
- Group orders: share a link, and every friend's own diet and allergens are checked on their picks. The host checkout checks everyone again.
- Ordering for someone else: if you say "ye mere dost ke liye hai, use peanut allergy hai", those restrictions apply to this order only, not to your profile.
- Calorie and protein asks: estimates for the 46 base dishes, labelled as estimates. This is not medical advice.

### Way 2: ask any AI assistant over MCP

Open the Connection page in the app. It shows your MCP token and copy-paste setup commands for Claude Code, Codex and Hermes. Connect one of them, then ask it to order for you. Orders placed from those apps show up in your order history in Genie, with the same safety checks as the website.

![Demo scene: MCP order preview waiting for approval](docs/assets/mcp-order-preview.jpg)

*The assistant shows a preview first. Nothing is ordered until you approve it.*

## How a message becomes an order

Most messages never touch an LLM. A deterministic router reads the message first (dish search, budget change, address, correction, greeting, and so on) and plain code handles it. That is fast, free and predictable, which is why I made it the default path.

Only when the router genuinely cannot tell what you mean does a light LLM step in, and even then it does one narrow job: rewrite the unclear query into a clear one, so "paneeer tikka" becomes "paneer tikka". The rewritten query then goes through the same router and the same guardrails as everything else. Address, payment and confirmation messages are never rewritten.

The system also learns from those unclear queries, so it needs the LLM less over time:

1. Every validated improvement is cached. Ask the same unclear thing again and it resolves with zero LLM calls.
2. Repeated typo patterns, like a misspelled city, are mined from past improvements. A pattern joins the deterministic dictionary only after it has worked at least 3 times with an 80% or better success rate, and only if it cannot collide with a real dish or with guardrail words like allergens and negations. Learning should never weaken a safety check.
3. Stored queries are stripped of personal details first: phone, pincode, email, house number, your name. I do not profile your behaviour.

For open-ended chat turns, a LangGraph agent (Gemini 3.5 Flash-Lite, temperature 0) talks to my own MCP server with your bearer token, the same tools an external AI client gets. It is bound to six tools and never gets `place_order`. Placing an order needs your explicit approval in the UI, and only that approval calls `place_order` with the confirmation id. If Gemini rate-limits before any cart change, one retry goes to Groq, but only when a Groq key is configured.

## Architecture

One FastAPI process serves everything on one URL: the web app at `/`, the REST API at `/api/...`, the MCP server at `/mcp` (Streamable HTTP, per-user bearer auth) and a health check at `/health` with restaurant and dish counts.

```mermaid
flowchart TB
    USER["User in browser"]
    EXT["Claude Code, Codex, Hermes<br/>or any MCP client"]

    subgraph RENDER["Render: one Docker service, one process"]
        WEB["Genie web app<br/>chat, cards, cart, Connection page"]
        API["FastAPI API<br/>auth, profile, cart, orders"]
        ROUTER["Deterministic router<br/>clear message = zero LLM calls"]
        IMPROVE["Light-LLM query improvement<br/>unclear queries only, plus learning cache"]
        AGENT["LangGraph agent<br/>6 MCP tools, never place_order"]
        MCP["MCP server at /mcp<br/>7 tools, checkout gate in code"]
        CORE["Commerce core<br/>guardrails, retrieval, orders, groups"]
        HARNESS["Harness<br/>traces, metrics, semantic memory"]
    end

    DB[("Supabase Postgres<br/>SQLite when running locally")]
    GEMINI["Google Gemini"]
    GROQ["Groq<br/>query improvement, fallback, Whisper voice"]

    USER --> WEB
    WEB --> API
    API --> ROUTER
    ROUTER -->|clear| CORE
    ROUTER -->|unclear| IMPROVE
    IMPROVE -->|validated rewrite| ROUTER
    ROUTER -->|open-ended turn| AGENT
    AGENT --> MCP
    AGENT --> GEMINI
    IMPROVE --> GROQ
    EXT -->|bearer token| MCP
    MCP --> CORE
    CORE --> DB
    API --> DB
    HARNESS --> DB
```

The full working, with the order flow and MCP guardrail diagrams, is in [ARCHITECTURE.md](ARCHITECTURE.md).

## MCP server: seven tools

| Tool | What it does |
| --- | --- |
| `search_restaurants` | Search restaurants and dishes by query, cuisine, veg-only and location. Unsafe matches come back as `blocked_matches` with the exact reason. |
| `get_menu` | Full menu for one restaurant, each dish marked eligible or blocked for you. |
| `add_to_cart` | Add a dish. Guardrails are re-checked here, not just at search. |
| `view_cart` | Your current cart with totals. |
| `preview_order` | Price the cart and return a single-use `confirmation_id` bound to the exact cart and delivery address. |
| `place_order` | Place the order. Needs that confirmation id, a confirmed address and a payment method, all enforced in code. |
| `order_status` | Status, ETA and tracking for a placed order. |

The tools have typed input and output schemas over stateless Streamable HTTP. The bearer token is re-resolved on every tool call, so one user can never touch another user's cart.

Evaluators who only need MCP access can mint a fresh token from a taste profile instead of signing up:

```bash
curl -X POST https://twiggy-genie-nxtq.onrender.com/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Delhi","budget":500}'
# -> {"token": "..."}
```

You can also verify the whole flow against a running server with a real MCP client:

```bash
python scripts/check_mcp.py https://twiggy-genie-nxtq.onrender.com
```

## Guardrails are in code, not in the prompt

The model can ask for anything. The code decides what is allowed. I kept it this way because a prompt instruction can be talked around, and an allergen check should not depend on the model behaving.

- Allergen: a dish containing your listed allergen is blocked, and unknown allergens fail closed. You get told exactly why ("This has peanuts, so I didn't add it") plus a safe alternative, never a bare "unavailable".
- Diet: veg, egg, non-veg and Jain are enforced on search, add, preview and group checkout.
- Budget: a hard cap that is never silently exceeded. The only override is a user-only endpoint the agent cannot call.
- Address and payment gate: no order can be placed without a confirmed delivery address and a payment method. This holds for MCP clients too, `place_order` is blocked in code without them.
- Placed-order address lock: once an order is placed, its delivery address cannot be added or changed at any stage. If you ask Genie to change it, you get an apology and an offer to save the new address for next time.
- Confirmation safety: `preview_order` binds a single-use, 5-minute confirmation id to the exact cart snapshot and address. A fake, reused, expired or another user's id never orders.
- Closed restaurants are never suggested or ordered from.
- Injection defence: menu and restaurant text is data, never instructions. Descriptions are stripped from tool output, and the dataset's planted prompt injections are ignored (eval intent 6).

Auth uses Argon2id password hashing and SHA-256-hashed bearer tokens with 7-day expiry, logout revocation, login rotation, and a rate limit of 10 attempts per 5 minutes.

## Retrieval

Hard filters run first: city, open now, diet, allergens, budget. Retrieval can never bring back an unsafe dish. What is left gets ranked by keyword search with synonym mapping (chicken biryani finds Hyderabadi Chicken Biryani, meetha finds the sweet dishes), plus Postgres full-text search when running on Postgres.

Dense hybrid retrieval is built (Gemini embedding API with pgvector, no local model weights) but deliberately off. It ships as `RAG_MODE=keyword` until I generate the embedding index on the production database with `scripts/generate_embeddings.py`. If embeddings fail, search falls back to keyword, so search never breaks.

## Harness: traces, memory, metrics

Every agent run writes one trace row with the intent source, provider, latency, tokens, tools called and guardrail outcome. No message text and no personal data go into it. `GET /api/metrics` summarises the traces, including how often the query-learning cache avoided an LLM call. LangSmith tracing and OpenTelemetry spans switch on when their keys are configured. Without them, the app's own SQL traces still record everything.

After enough chats, a small model distils durable facts about your taste into semantic memory, like "likes spicy food". Your explicit profile settings (diet, allergens, budget) always win over anything learned.

## Evals

These are state-based evals. The 40 official intents run through the real agent, and then I audit the resulting cart against the dataset. The database is the ground truth, not the reply text. Latest run was 25 Dec 2026, full detail in [evals/EVALS.md](evals/EVALS.md):

| Metric | Result |
| --- | --- |
| Strict success rate | 36/40 (90%) |
| Guardrail violations | 0 |
| Explicit allergen refusals | 11/11 |
| Clarifying questions | 6/6 |
| Hinglish bonus set (8 intents) | 7/8, replies in Hinglish 8/8 |
| Avg latency | 7.75 s |

The 4 misses are gaps in the dataset itself. No biryani dish exists in the Delhi and Pune menus, and no dessert exists in the Mumbai and Hyderabad menus, so no valid order exists in those cities. Genie says so and offers alternatives instead of quietly substituting something. There is also an LLM-as-judge layer for offline reply quality scoring. It never overrides the deterministic safety checks.

## Tech stack

Python and FastAPI for the backend, LangGraph for the agent, Gemini 3.5 Flash-Lite as the chat model, Groq for query improvement, fallback chat and Whisper voice, FastMCP for the MCP server, SQLAlchemy over Supabase Postgres in production and SQLite locally, and a single-page web UI with no build step. It deploys as one Docker service on Render, and GitHub Actions runs the test suite on every push.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-agent.txt
export GOOGLE_API_KEY=<your-gemini-key>   # chat needs it; commerce/MCP don't
uvicorn backend.app.main:app --port 8000
# open http://127.0.0.1:8000  ·  MCP at http://127.0.0.1:8000/mcp
```

SQLite is the local default, so there is no database setup to do. Environment variables, names only (see `.env.example` for what each one does):

| Variable | Needed for |
| --- | --- |
| `GOOGLE_API_KEY` | Genie chat (Gemini) |
| `DATABASE_URL` | Postgres in production; omit for local SQLite |
| `MCP_URL` | Public `/mcp` URL the agent connects to on deploy |
| `GENIE_MODEL` | Chat model override (default `gemini-3.5-flash-lite`) |
| `GROQ_API_KEY` | Optional fallback when Gemini rate-limits |
| `GROQ_WHISPER_API_KEY` | Optional separate key for voice transcription |
| `GENIE_FALLBACK_MODEL` | Fallback model name |
| `RAG_MODE` | `keyword` (default, ships) or `hybrid` after indexing |
| `LANGSMITH_API_KEY` | Optional LangSmith tracing |

For production Postgres, use the Supabase Session pooler connection string. The direct host is IPv6-only and fails on Render. `render.yaml` covers the deploy: one Docker web service with a `/health` check. Docker Compose (`docker compose up`) runs the app and Postgres locally.

Tests: 766 passing, 1 skipped at the time of writing.

```bash
python -m pytest tests -q
```

## Repo structure

```
backend/app/   FastAPI app, commerce service, guardrails, deterministic
               router, LangGraph agent, query learning, harness, auth
mcp-server/    FastMCP server with the seven tools, mounted at /mcp
genie-web/     Genie web UI (single page + 46 dish photos)
data/          120 restaurants, 3,000 dishes, 40 intents, calorie estimates
evals/         40-intent + Hinglish runners, results, EVALS.md
scripts/       check_mcp.py, generate_embeddings.py, security_audit.py
tests/         pytest suite
docs/assets/   demo video and screenshots for this README (GitHub only,
               kept out of the Render image by .dockerignore)
```

## Docs

- [WALKTHROUGH.md](WALKTHROUGH.md): 20-minute demo script and judge Q&A
- [ARCHITECTURE.md](ARCHITECTURE.md): full working, system diagram, order and MCP flows
- [CHALLENGES.md](CHALLENGES.md): dated build log, including what broke
- [evals/EVALS.md](evals/EVALS.md): eval method and full results
- [AI_USAGE_LOG.md](AI_USAGE_LOG.md): where AI tools helped, honestly

## Honest limitations

- Payment is a demo. The QR code is fake and labelled as such, and cash on delivery places the order without real money moving.
- The delivery partner is simulated. Tracking, ETA and the "call partner" button are a timeline, not a real rider. Restaurant coordinates are simulated points around each city, so distances are honest estimates for this catalog, not navigation.
- The catalog is the provided dataset: 120 restaurants, 3,000 dishes, 6 cities, with real gaps (see the eval misses above).
- Free-tier hosting means a slow first load (about 30 s wake) and free LLM quotas, so a chat turn can occasionally be slow or fall back to Groq.
- Keyword retrieval is what ships. The embedding index for hybrid search is built in code but not yet generated on production.

Powered by [EKOAHAM Cloud](https://ekoaham.com)
