# Deploy Twiggy Genie (one service, one live URL)

The FastAPI process serves everything on one domain:
- `/` Genie web app
- `/api/...` commerce + chat API
- `/mcp` MCP server (Streamable HTTP, bearer auth) — evaluators connect here
- `/health` health check

## What you need (all free)
1. **Supabase** project (Postgres) — copy the **Session pooler**
   connection string (`...pooler.supabase.com:5432`). The direct
   `db.<ref>.supabase.co` host is IPv6-only and fails on Render; do
   not enable the paid IPv4 add-on.
2. **Google AI Studio** API key (Gemini) for Genie.
3. **Render** account connected to the GitHub repo.

## Steps
1. Push this repo to GitHub (public).
2. Render → New → Blueprint → pick the repo (`render.yaml` is included),
   or New → Web Service → Docker.
3. Set environment variables in Render:
   - `DATABASE_URL` = Supabase connection string (never commit it)
   - `GOOGLE_API_KEY` = Gemini key (never commit it)
   - `MCP_URL` = `https://<your-render-domain>/mcp`
   - `GENIE_MODEL` = `gemini-3.5-flash-lite` (already in render.yaml)
   - `GROQ_API_KEY` = optional Groq key; Genie retries a turn on Groq
     (`GENIE_FALLBACK_MODEL`, default `groq/openai/gpt-oss-120b`) only when
     Gemini rate-limits (429/503) before any cart mutation. Leave unset to
     disable. Free Groq limits are tight (100 requests/day, 8K tokens/min),
     so this is a safety net, not a second primary.
4. Deploy, then verify:
   - `https://<domain>/health` → `{"ok": true, "restaurants": 120, "dishes": 3000}`
   - `python scripts/check_mcp.py https://<domain>` → full MCP order flow
   - Open the site in an incognito window, create an account, and
     order end to end (chat → review → demo QR/COD → tracking).
   - `RAG_MODE` stays `keyword` until the embedding index is built
     on Supabase (`python -m scripts.generate_embeddings`), then flip
     to `hybrid`.
5. Keep the service up until 31 Jan 2027. Free Render services sleep when
   idle and wake on request (first hit is slow) — acceptable, but check the
   link daily during judging.

## Notes
- One worker only: LangGraph turn serialization assumes a single API process.
- SQLite is for local dev; production must use Postgres so tokens, carts and
  orders survive restarts (MCP and REST share the same database).
