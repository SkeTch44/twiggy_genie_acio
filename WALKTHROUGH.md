# Twiggy Genie — 20-minute walkthrough

**Pitch (say this first):** "Twiggy Genie lets you order food by just
saying it — in English or Hinglish, typed or spoken. The same seven MCP
tools power our own chat app and any external AI client like Claude Code,
and every safety rule — allergens, diet, budget, address — is enforced in
code, not in a prompt."

- Live: https://twiggy-genie-nxtq.onrender.com (open it ~1 minute before
  the demo; free tier takes ~30 seconds to wake)
- Repo: https://github.com/SkeTch44/twiggy_genie_acio
- Architecture, full working and diagrams: [ARCHITECTURE.md](ARCHITECTURE.md)

## The 20 minutes

| Time | Part |
| --- | --- |
| 0–2 | Pitch + problem: ordering through AI chat, safely |
| 2–8 | Live Genie demo (script below) |
| 8–12 | MCP demo: Connection page → external client → same order |
| 12–16 | Architecture + guardrails in code |
| 16–18 | Evals and tests, honest numbers |
| 18–20 | Limitations + what I would build next |

## Live demo script (type these in order)

Use an account whose profile has a peanut allergy and a ₹500 budget — the
refusal below then works on screen.

1. **Normal order** — type: `Paneer butter masala under ₹300`
   Expect: dish cards with photos, prices inside budget, distance + ETA.
   Say: "Cards come from deterministic search after hard filters — city,
   open now, diet, allergens, budget. The LLM cannot bring back an unsafe
   dish."
2. **Hinglish** — type: `Jain khana chahiye, bina pyaaz lehsun`
   Expect: Jain options, reply in Hinglish.
   Say: "Hinglish in, Hinglish out. Jain means no onion, no garlic — that
   filter is code, not the model being careful."
3. **Allergen refusal** — type: `Peanut chikki khana hai`
   Expect: explicit refusal naming peanut, safe alternative offered, cart
   unchanged.
   Say: "It names the allergen and offers an alternative. A bare
   'unavailable' would fail our own eval."
4. **Typo / unclear query** — type: `paneeer tikka chahiye`
   Expect: paneer tikka cards anyway.
   Say: "Clear queries never touch an LLM — a deterministic router handles
   them. Only unclear ones go to a light LLM that just rewrites the query;
   then the same router and guardrails run. The improvement is cached, so
   the same typo next time costs zero LLM calls, and repeated patterns get
   promoted into the dictionary only after proving themselves — never
   touching allergen or negation words."
5. **Order + address gate** — type: `Order the first one`, then try to
   pay before giving an address.
   Expect: payment stays locked until a delivery address is given in chat
   and confirmed ("Address sahi hai").
   Say: "Address and payment are mandatory before placement — in code, for
   the app and for MCP clients. No address, no order, whoever is asking."
6. **Place + track** — confirm the address, choose Cash on Delivery.
   Expect: order placed with an order ID, tracking timeline starts.
   Say: "The agent never placed this order. It only ever gets six tools —
   `place_order` is not one of them. My tap on approve is what placed it,
   with a single-use confirmation id bound to this exact cart and
   address."
7. **Optional, if time** — voice: tap the mic, say a dish, show the
   transcript landing in the box for review before sending. Or group
   order: share the link, show a friend's allergen being checked on their
   pick.

**If the live site is slow or down, say:** "Free-tier hosting — while it
wakes, here is the same build running locally, and here is the test suite:
766 passing." Then demo on localhost and keep going. Do not wait on a
spinner.

## MCP demo (minutes 8–12)

1. Open the **Connection** page in the app. Show the token and the
   copy-paste commands for Claude Code, Codex and Hermes.
   Say: "This is my account's token. An external AI client with this token
   orders as me — same cart, same guardrails, orders show in my history."
2. In the connected client, ask it to search and add a dish, then
   `preview_order`, then place it. Show the order appearing in the app.
3. Show the seven tools (list them; the table is in the README):
   `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
   `preview_order`, `place_order`, `order_status`.
4. Guardrail traps, pick one or two:
   - Ask the client to add a peanut dish → blocked, reason returned.
   - Call `place_order` with a made-up confirmation id → rejected.
   - Call `place_order` without address/payment → blocked in code.
   Say: "The client can ask for anything. The code decides."

## Architecture talking points (minutes 12–16)

- **One process, one URL.** FastAPI serves the web app, the REST API, the
  MCP server at `/mcp`, and the LangGraph agent. Genie connects to our own
  MCP server with the user's token — no private shortcut.
- **Deterministic first, LLM last.** A code router handles clear messages
  with zero LLM calls. The LLM only rewrites unclear queries, and a
  LangGraph agent (Gemini 3.5 Flash-Lite) handles open-ended turns through
  the MCP tools. Prices, cart, guardrails and orders are always code.
- **Guardrails in code, not prompt.** Allergen (fail closed), diet, budget
  hard cap, closed restaurants, address + payment gate, placed-order
  address lock, single-use confirmation id bound to cart + address.
- **The agent never gets `place_order`.** Six tools for the model; placing
  needs the human's explicit approval in the UI.
- **Per-user isolation.** Argon2id passwords, hashed bearer tokens
  re-resolved on every MCP call. One user cannot touch another's cart.
- **Injection defence.** Menu text is data, never instructions;
  descriptions are stripped from tool output. The dataset's planted
  injections are ignored — that is eval intent 6.
- **Retrieval, honestly.** Keyword + synonym ranking after hard filters is
  what ships. Hybrid embedding search (Gemini embeddings + pgvector) is
  built but off until the index is generated on production — I will not
  claim it is live.
- **Harness.** Every run writes a trace (provider, latency, tokens, tools,
  guardrail outcome, no personal data) summarised at `/api/metrics`;
  LangSmith/OpenTelemetry switch on with keys. Semantic memory learns
  taste facts, but explicit diet/allergen settings always win.

## Evals and tests (minutes 16–18)

Say the method first: "We run the 40 official intents through the real
agent and audit the resulting cart in the database. The database is the
ground truth, not the reply."

- Strict success **36/40 (90%)**, guardrail violations **0**
- Allergen refusals **11/11**, clarifying questions **6/6**
- Hinglish bonus set **7/8**, replies in Hinglish 8/8
- The 4 misses are dataset gaps — no biryani in Delhi/Pune menus, no
  dessert in Mumbai/Hyderabad — verified in the data; Genie offers
  alternatives instead of substituting silently
- **766 pytest tests passing, 1 skipped**; CI runs them on every push
- LLM-as-judge exists offline for reply quality; it never overrides the
  deterministic safety gate

## Likely questions, short honest answers

**Why guardrails in code instead of a good prompt?**
"A prompt is a request; code is a guarantee. An external AI client I do
not control drives these tools. If safety lived in my prompt, their client
could skip it. In code, every caller gets the same checks."

**Why deterministic router + LLM instead of a full agent?**
"Most food messages are simple — a dish, a budget, an address. Code
handles those instantly, free, and the same way every time. The LLM earns
its place only on genuinely unclear messages, and even there it just
rewrites the query. That is also why latency and token cost stay low, and
the learning cache makes LLM calls rarer over time."

**How does MCP auth work?**
"Each account has a bearer token, stored hashed. The server re-resolves it
on every tool call, so tools always act as that one user. Logout revokes
it; tokens expire in 7 days."

**What happens if the LLM hallucinates a dish or price?**
"It cannot invent one into the cart. Search returns real dishes from the
dataset, `add_to_cart` takes a dish id, and preview prices the cart from
the database. A hallucinated id simply fails."

**What are the limitations?**
"Payment is a labelled demo QR or cash on delivery — no real money. The
delivery partner and restaurant coordinates are simulated, so ETAs are
estimates for this catalog. The dataset has real gaps, which cost us the
4 eval misses. Free-tier hosting means a ~30-second wake and occasional
slow turns. Hybrid embedding search is built but not switched on yet."

**What would you build next?**
"Generate the embedding index and turn on hybrid retrieval, add real
payment and a real rider feed behind the same confirmation flow, and grow
the eval set — more Hinglish, more group-order and correction cases — so
the learning cache promotions are measured, not just gated."

## Pre-demo checklist

- [ ] Open the live link ~1 minute early; confirm `/health` responds
- [ ] Logged in on the demo account (peanut allergy, ₹500 budget), cart empty
- [ ] Connection page open in a second tab; external MCP client connected
- [ ] Local server running as backup (`uvicorn backend.app.main:app`)
- [ ] Backup screenshots/video of a full order flow, in case of network issues
- [ ] Close extra tabs and notifications; camera and mic tested
- [ ] Water nearby. Speak slowly; the demo does the convincing
