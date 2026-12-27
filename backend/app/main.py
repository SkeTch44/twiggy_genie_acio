"""Twiggy Commerce API + Genie chat endpoint (FastAPI).

Run: uvicorn backend.app.main:app --reload --port 8000
"""
import os
import asyncio
import json
from contextlib import suppress
import logging
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from . import service, auth, langgraph_runtime, harness, query_learning
from .profiles import Profile
from typing import Literal
from pathlib import Path

# MCP mounted in-process at /mcp: one public URL for REST + Genie + MCP,
# one shared database, so an eval token works as the MCP bearer token and
# evaluators can reach the MCP server on the same live link.
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location(
    "twiggy_mcp_server",
    Path(__file__).resolve().parents[2] / "mcp-server" / "server.py")
_mcp_module = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_mcp_module)
_mcp_app = _mcp_module.app
from contextlib import asynccontextmanager as _acm
@_acm
async def _lifespan(app):
    # FastMCP session manager can start once per process; tolerate repeat
    # lifespan entries (tests enter the app context more than once).
    try:
        async with _mcp_app.lifespan(app):
            yield
    except RuntimeError:
        yield
harness.configure_langsmith()
app = FastAPI(title="Twiggy Genie", lifespan=_lifespan)


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
    password: str = Field(min_length=1, max_length=128)


class SignupIn(LoginIn):
    password: str = Field(min_length=10, max_length=128)
    # Name/email/password only. Taste is optional, never a signup step:
    # fresh accounts are unrestricted until the user states otherwise.
    profile: Profile = Profile()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    chat_id: str | None = Field(default=None, max_length=128)
    # Optional browser geolocation; distance/ETA origin for this turn.
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode='after')
    def coordinates_pair(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError('provide both lat and lng or neither')
        return self


class ApprovalIn(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=128)
    approved: Literal[True]
    address_id: str | None = Field(default=None, max_length=128)
    payment_method: Literal['cod', 'demo_qr'] | None = None


class AddressIn(BaseModel):
    recipient_type: Literal['self', 'other'] = 'self'
    recipient_name: str = Field(min_length=1, max_length=80)
    phone: str = Field(min_length=10, max_length=20)
    address_line: str = Field(min_length=8, max_length=500)
    landmark: str = Field(default='', max_length=200)
    city: str = Field(min_length=1, max_length=80)
    # Optional pinned drop-point coordinates (use current location).
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode='after')
    def coordinates_pair(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError('provide both lat and lng or neither')
        return self


def _auth(authorization: str | None):
    token = authorization[7:].strip() if authorization and authorization.startswith("Bearer ") else ""
    user = service.store.user_for_token(token)
    if not user:
        raise HTTPException(401, "invalid token")
    return user


@app.get("/health")
def health():
    return {"ok": True, "restaurants": len(service.store.restaurants),
            "dishes": len(service.store.dishes),
            # Lets an operator spot a missing key before users hit chat.
            "agent_configured": bool(
                os.environ.get('GOOGLE_API_KEY', '').strip()
                or os.environ.get('GEMINI_API_KEY', '').strip()),
            "voice_configured": bool(
                os.environ.get('GROQ_WHISPER_API_KEY', '').strip()
                or os.environ.get('GROQ_API_KEY', '').strip()),
            "langsmith_configured": harness.langsmith_configured(),
            # Which commit is actually serving: health OK alone
            # does not prove a fresh deploy replaced the old code.
            "commit": (os.environ.get('RENDER_GIT_COMMIT', '')
                       .strip()[:12] or None)}


@app.get("/api/mcp-token")
def mcp_token_status(authorization: str | None = Header(None)):
    return {"exists": service.store.has_mcp_token(_auth(authorization))}
@app.post("/api/mcp-token")
def mcp_token_create(authorization: str | None = Header(None)):
    return {"token": service.store.create_mcp_token(_auth(authorization))}
@app.delete("/api/mcp-token")
def mcp_token_revoke(authorization: str | None = Header(None)):
    service.store.revoke_mcp_token(_auth(authorization)); return {"revoked": True}
@app.post("/api/eval/token")
def eval_token(profile: Profile):
    # Required contract: fresh user from profile -> {"token": ...}
    token = service.store.create_user(profile.model_dump())
    return {"token": token}


import time as _time
from collections import defaultdict, deque
_auth_hits = defaultdict(deque)

def _rate_limit(key, limit=10, window=300):
    now = _time.time()
    hits = _auth_hits[key]
    while hits and hits[0] < now - window:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(429, 'too many attempts, try again later')
    hits.append(now)


# ---------- voice: Groq Whisper, transcript only, never auto-order ----------
VOICE_MAX_BYTES = 5 * 1024 * 1024
VOICE_MAX_MS = 60_000

async def _groq_transcribe(audio: bytes, content_type: str):
    key = (os.environ.get('GROQ_WHISPER_API_KEY', '').strip()
           or os.environ.get('GROQ_API_KEY', '').strip())
    if not key:
        raise HTTPException(503, 'Voice is not set up yet. Type it instead.')
    ext = {'audio/webm': 'webm', 'audio/mp4': 'mp4', 'audio/mpeg': 'mp3',
           'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/ogg': 'ogg',
           'audio/m4a': 'm4a', 'audio/x-m4a': 'm4a'}.get(
               content_type.split(';')[0].strip(), 'webm')
    import httpx
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(
                'https://api.groq.com/openai/v1/audio/transcriptions',
                headers={'Authorization': f'Bearer {key}'},
                files={'file': (f'voice.{ext}', audio, content_type)},
                # No language field: Whisper auto-detects English/Hinglish/Hindi.
                data={'model': 'whisper-large-v3-turbo',
                      'response_format': 'json',
                      'prompt': 'Food order in English, Hindi or Hinglish. '
                                'Dishes like paneer butter masala, methai, dosa, '
                                'biryani, chole bhature, spicy, under 100 rupees.'})
    except Exception:
        raise HTTPException(502, 'Voice service could not be reached. Try again or type it.')
    if r.status_code != 200:
        raise HTTPException(502, 'Could not transcribe that. Try again or type it.')
    out = r.json()
    return {'text': (out.get('text') or '').strip(),
            'language': out.get('language')}

@app.post('/api/voice/transcribe')
async def voice_transcribe(request: Request,
                           authorization: str | None = Header(None)):
    user = _auth(authorization)
    _rate_limit('voice:' + str(user['id']), limit=10, window=300)
    ctype = request.headers.get('content-type', '')
    if not ctype.startswith('audio/'):
        raise HTTPException(415, 'Send an audio recording.')
    try:
        duration_ms = int(request.headers.get('x-duration-ms', '0'))
    except ValueError:
        duration_ms = 0
    if duration_ms > VOICE_MAX_MS:
        raise HTTPException(413, 'Recording too long. Keep it under 60 seconds.')
    audio = await request.body()
    if not audio:
        raise HTTPException(400, 'Empty recording.')
    if len(audio) > VOICE_MAX_BYTES:
        raise HTTPException(413, 'Recording too large. Keep it under 60 seconds.')
    out = await _groq_transcribe(audio, ctype)
    if not out['text']:
        raise HTTPException(422, 'Could not hear any words. Try again closer to the mic.')
    return out


@app.post('/api/auth/signup', status_code=201)
def signup(body: SignupIn):
    _rate_limit('signup:' + body.email.strip().lower())
    token = auth.signup(service.store, body.email, body.password, body.profile.model_dump())
    if not token:
        raise HTTPException(409, 'account could not be created')
    return {'token': token}


@app.post('/api/auth/login')
def login(body: LoginIn):
    _rate_limit('login:' + body.email.strip().lower())
    token = auth.login(service.store, body.email, body.password)
    if not token:
        raise HTTPException(401, 'invalid credentials')
    return {'token': token}


@app.post('/api/auth/logout')
def logout(authorization: str | None = Header(None)):
    service.store.revoke_token(_auth(authorization))
    return {'ok': True}


@app.post('/api/profile/budget-override')
def budget_override(authorization: str | None = Header(None)):
    # Explicit user approval to exceed budget for 10 minutes. The agent
    # cannot call this; it is a direct authenticated user action.
    return service.store.set_budget_override(_auth(authorization))


@app.put('/api/profile')
def update_profile(body: Profile, authorization: str | None = Header(None)):
    return service.store.update_profile(_auth(authorization), body.model_dump())


@app.get('/api/profile')
def profile(authorization: str | None = Header(None)):
    # Saved taste, not the per-order override: ordering nonveg for a
    # friend must not rewrite a veg user's profile.
    user = dict(_auth(authorization))
    if '_saved_diet' in user:
        user['diet'] = user['_saved_diet']
        user['allergens'] = user['_saved_allergens']
    return user


class RestrictionsIn(BaseModel):
    diet: Literal['veg', 'jain', 'eggetarian', 'nonveg'] | None = None
    allergens: list[str] = Field(default_factory=list, max_length=30)


@app.put('/api/order-restrictions')
def order_restrictions(body: RestrictionsIn,
                       authorization: str | None = Header(None)):
    """Per-order taste stated in chat; clears after placement/delete."""
    user = _auth(authorization)
    restrictions = {}
    if body.diet:
        restrictions['diet'] = body.diet
    if body.allergens or body.diet:
        from .profiles import normalize_allergen
        restrictions['allergens'] = sorted(
            {normalize_allergen(a) for a in body.allergens})
    return {'order_restrictions': service.store.set_order_restrictions(
        user, restrictions)}


class ChatSaveIn(BaseModel):
    title: str = Field(default='New chat', max_length=80)
    messages: list[dict] = Field(default_factory=list, max_length=100)


@app.get('/api/chats')
def list_chats(authorization: str | None = Header(None)):
    return {'chats': service.store.list_chats(_auth(authorization))}


@app.put('/api/chats/{chat_id}')
def save_chat(chat_id: str, body: ChatSaveIn,
              authorization: str | None = Header(None)):
    if not chat_id.replace('-', '').replace('_', '').isalnum():
        raise HTTPException(422, 'invalid chat id')
    return service.store.save_chat(
        _auth(authorization), chat_id, body.title, body.messages)


@app.delete('/api/chats/{chat_id}')
def delete_chat(chat_id: str, authorization: str | None = Header(None)):
    user = _auth(authorization)
    deleted = service.store.delete_chat(user, chat_id)
    langgraph_runtime.runtime.delete_chat_context(user['id'])
    service.store.set_order_restrictions(user, {})
    return {'deleted': deleted}


@app.get("/api/restaurants")
def restaurants(authorization: str | None = Header(None), query: str = "",
                cuisine: str | None = None, veg_only: bool = False,
                max_price: int | None = None, min_rating: float | None = None,
                city: str | None = None, max_eta_min: int | None = None, limit: int = 10,
                lat: float | None = Query(default=None, ge=-90, le=90),
                lng: float | None = Query(default=None, ge=-180, le=180)):
    user = _auth(authorization)
    if (lat is None) != (lng is None):
        raise HTTPException(422, 'provide both lat and lng or neither')
    return service.search_restaurants(user, query, cuisine, veg_only,
                                      max_price, min_rating, city, limit,
                                      max_eta_min, lat, lng)


@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, authorization: str | None = Header(None),
         lat: float | None = Query(default=None, ge=-90, le=90),
         lng: float | None = Query(default=None, ge=-180, le=180)):
    if (lat is None) != (lng is None):
        raise HTTPException(422, 'provide both lat and lng or neither')
    return service.get_menu(_auth(authorization), restaurant_id, lat, lng)


@app.post("/api/cart/add")
def cart_add(dish_id: str, quantity: int = 1,
             operation: Literal['add', 'set_quantity', 'remove', 'replace'] = 'add',
             replace_dish_id: str | None = None, authorization: str | None = Header(None)):
    return service.add_to_cart(_auth(authorization), dish_id, quantity, operation, replace_dish_id)


@app.get("/api/cart")
def cart(authorization: str | None = Header(None)):
    return service.view_cart(_auth(authorization))


@app.post("/api/orders/preview")
def preview(authorization: str | None = Header(None)):
    return service.preview_order(_auth(authorization))


@app.get('/api/addresses')
def addresses(authorization: str | None = Header(None)):
    return {'addresses': service.store.list_addresses(_auth(authorization))}


@app.post('/api/addresses', status_code=201)
def create_address(body: AddressIn, authorization: str | None = Header(None)):
    out = service.store.create_address(_auth(authorization), body.model_dump())
    if 'error' in out:
        raise HTTPException(422, out['message'])
    return out


@app.post('/api/addresses/{address_id}/confirm')
def confirm_address(address_id: str,
                    authorization: str | None = Header(None)):
    # Human-in-the-loop review tick for a chat-given or saved address.
    out = service.store.confirm_address(_auth(authorization), address_id)
    if 'error' in out:
        raise HTTPException(404, out['message'])
    return out


@app.put('/api/addresses/{address_id}')
def update_address(address_id: str, body: AddressIn,
                   authorization: str | None = Header(None)):
    out = service.store.update_address(
        _auth(authorization), address_id, body.model_dump())
    if 'error' in out:
        raise HTTPException(422, out['message'])
    return out


@app.post("/api/orders/place")
def place(confirmation_id: str, address_id: str | None = None,
          payment_method: Literal['cod', 'demo_qr'] | None = None,
          authorization: str | None = Header(None)):
    # UI placement requires a saved delivery address; the MCP place_order
    # tool contract is unchanged for external clients/evaluators.
    return service.place_order(_auth(authorization), confirmation_id,
                               address_id=address_id, require_address=True,
                               payment_method=payment_method,
                               require_checkout=True)


@app.get("/api/orders")
def orders(authorization: str | None = Header(None)):
    return service.list_orders(_auth(authorization))


@app.get("/api/orders/latest")
def latest_order(authorization: str | None = Header(None)):
    return service.latest_order(_auth(authorization))


@app.get("/api/orders/{order_id}")
def status(order_id: str, authorization: str | None = Header(None)):
    return service.order_status(_auth(authorization), order_id)


@app.post('/api/orders/{order_id}/cancel')
def cancel(order_id: str, authorization: str | None = Header(None)):
    return service.cancel_order(_auth(authorization), order_id)


def _agent_error(exc):
    """(log detail, user message) for a failed Genie turn.

    Log detail is server-side only and secret-redacted; config errors
    (missing API key) tell the operator exactly what to fix instead of
    the generic unavailable line.
    """
    import re as _re
    from .langgraph_agent import AgentConfigError
    detail = _re.sub(r'(Bearer\s+|hsurr:|sk-)[^\s\'"]+', r'\1<redacted>',
                     f'{type(exc).__name__}: {exc}')[:500]
    if isinstance(exc, AgentConfigError):
        return detail, f'Genie is not configured on the server: {exc}'
    return detail, 'Agent unavailable. Check your cart before retrying.'


@app.post("/api/genie/chat")
async def genie_chat(body: ChatIn, authorization: str | None = Header(None)):
    user = _auth(authorization)
    try:
        return await langgraph_runtime.runtime.chat(authorization[7:].strip(), user['id'], body.message, location=(body.lat, body.lng) if body.lat is not None else None, chat_id=body.chat_id)
    except ImportError:
        raise HTTPException(503, "LangGraph dependencies are unavailable") from None
    except TimeoutError:
        raise HTTPException(504, "Agent timed out. Check your cart before trying again.") from None
    except Exception as exc:
        detail, message = _agent_error(exc)
        logging.getLogger(__name__).warning("Agent failed: %s", detail)
        raise HTTPException(502, message) from None


@app.post('/api/genie/chat/stream')
async def genie_chat_stream(body: ChatIn, authorization: str | None = Header(None)):
    user = _auth(authorization)
    token = authorization[7:].strip()

    async def events():
        queue = asyncio.Queue(maxsize=64)

        async def emit(kind, data):
            await queue.put((kind, data))

        async def produce():
            # Perceived latency: human status before any LLM/tool work.
            await emit('status', {'message': 'Looking for tasty options near you…'})
            try:
                out = await langgraph_runtime.runtime.chat(token, user['id'], body.message, emit=emit, location=(body.lat, body.lng) if body.lat is not None else None, chat_id=body.chat_id)
                await emit('final', out)
            except Exception as exc:
                detail, message = _agent_error(exc)
                logging.getLogger(__name__).warning('Stream failed: %s', detail)
                await emit('error', {'message': message})

        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    kind, data = await asyncio.wait_for(queue.get(), 10)
                except TimeoutError:
                    yield ': heartbeat\n\n'
                    continue
                yield f'event: {kind}\ndata: {json.dumps(data, ensure_ascii=True)}\n\n'
                if kind in ('final', 'error'):
                    break
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})


@app.post('/api/genie/approve')
async def genie_approve(body: ApprovalIn, authorization: str | None = Header(None)):
    user = _auth(authorization)
    if not body.address_id:
        return {'error': 'address_required',
                'message': 'Add a delivery address before placing the order.'}
    if not body.payment_method:
        return {'error': 'payment_required',
                'message': 'Choose payment first: Cash on Delivery '
                           'or demo QR.'}
    try:
        return await langgraph_runtime.runtime.approve(authorization[7:].strip(), user['id'], body.confirmation_id, address_id=body.address_id, payment_method=body.payment_method)
    except Exception as exc:
        logging.getLogger(__name__).warning("Approval failed: %s", type(exc).__name__)
        raise HTTPException(502, "Order outcome uncertain. Check your order status before retrying.") from None




@app.get('/api/orders/{order_id}/track')
async def track_order(order_id: str, authorization: str | None = Header(None)):
    user = _auth(authorization)
    async def events():
        last = None
        for _ in range(120):
            out = service.order_status(user, order_id)
            if out.get('status') != last:
                last = out.get('status')
                yield f"event: status\ndata: {json.dumps(out)}\n\n"
                if last in ('delivered', 'cancelled') or 'error' in out:
                    break
            await asyncio.sleep(2)
    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})


@app.get('/api/metrics')
def metrics():
    return {'restaurants': len(service.store.restaurants),
            'dishes': len(service.store.dishes),
            'model': __import__('os').environ.get('GENIE_MODEL', 'gemini-3.5-flash-lite'),
            'tools': 7, 'guardrails': ['allergen', 'diet', 'budget', 'closed', 'confirmation'],
            'rag_mode': os.environ.get('RAG_MODE', 'keyword'),
            'traces': harness.trace_summary(service.store.engine),
            'query_learning': query_learning.metrics(
                service.store.engine)}


@app.post('/api/groups')
def create_group(authorization: str | None = Header(None)):
    return service.create_group(_auth(authorization))


@app.get('/api/groups/{code}')
def view_group(code: str, authorization: str | None = Header(None)):
    return service.view_group(_auth(authorization), code)


@app.post('/api/groups/{code}/add')
def add_to_group(code: str, dish_id: str, quantity: int = 1,
                 authorization: str | None = Header(None)):
    return service.add_to_group(_auth(authorization), code, dish_id, quantity)


@app.post('/api/groups/{code}/checkout')
def checkout_group(code: str, authorization: str | None = Header(None)):
    return service.checkout_group(_auth(authorization), code)


_WEB_DIR = Path(__file__).resolve().parents[2] / "genie-web"


@app.get("/")
def home():
    return FileResponse(_WEB_DIR / "index.html")


@app.get("/logo-128.webp")
def logo():
    return FileResponse(_WEB_DIR / "logo-128.webp", media_type="image/webp")


@app.get("/food/small/{name}")
def food_image(name: str):
    # Dish photos only: plain filename, webp, inside genie-web/food/small.
    if "/" in name or "\\" in name or not name.endswith(".webp"):
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Route not found"}}, status_code=404)
    path = _WEB_DIR / "food" / "small" / name
    if not path.is_file():
        return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Route not found"}}, status_code=404)
    return FileResponse(path, media_type="image/webp")

# Mounted last so REST routes match first; /mcp falls through to MCP.
app.mount("/", _mcp_app)
