"""Genie runtime: ADK plans, MCP executes, explicit UI approval commits.
Durable ADK sessions and SQL approvals; one API worker for turn serialization.
"""
import asyncio
import logging
import time
from contextlib import aclosing
from .adk_agent import create_genie_agent, connection_settings, fallback_model, DISCOVERY_TOOLS
from .mcp_contract import validate_output
from .genie_state import GenieState, session_url
from . import service
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)
APP_NAME = 'twiggy_genie'


def tool_payload(name, response):
    """Accept only validated structured MCP output, not free-form model text."""
    if not isinstance(response, dict) or response.get('isError') or response.get('is_error'):
        return None
    data = response.get('structuredContent', response.get('structured_content', response))
    try:
        return validate_output(name, data)
    except (ValueError, TypeError, KeyError):
        return None


class TurnResult:
    def __init__(self):
        self.trace = []
        self.reply = ''
        self.cart = None
        self.preview = None
        self.usage = {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0}
        self.usage_available = False

    def consume(self, event):
        for call in event.get_function_calls():
            if call.name not in DISCOVERY_TOOLS:
                raise RuntimeError('Unexpected agent tool')
            self.trace.append({'tool': call.name, 'stage': 'call'})
            # A potential mutation or new preview invalidates any previous preview.
            if call.name in ('add_to_cart', 'preview_order'):
                self.preview = None
        for response in event.get_function_responses():
            name = response.name
            if name not in DISCOVERY_TOOLS:
                raise RuntimeError('Unexpected tool response')
            result = tool_payload(name, response.response)
            ok = result is not None and 'error' not in result
            self.trace.append({'tool': name, 'stage': 'result', 'ok': ok, **({'error': result['error']} if result and 'error' in result else {})})
            if ok and name in ('add_to_cart', 'view_cart', 'preview_order'):
                self.cart = {k: result[k] for k in ('restaurant_id', 'items', 'total', 'total_calories_kcal')}
            if ok and name == 'preview_order' and result['within_budget']:
                self.preview = result
        usage = getattr(event, 'usage_metadata', None)
        if usage is not None and not getattr(event, 'partial', False):
            self.usage_available = True
            for key, field in [('input_tokens', 'prompt_token_count'), ('output_tokens', 'candidates_token_count'), ('total_tokens', 'total_token_count')]:
                self.usage[key] += getattr(usage, field, 0) or 0
        if event.is_final_response() and event.content:
            parts = event.content.parts or []
            text = ''.join(p.text or '' for p in parts if not getattr(p, 'thought', False))
            if text:
                self.reply = text

    def output(self):
        reply = self.reply
        if not reply:
            blocked = [t for t in self.trace if t.get('stage') == 'result' and not t.get('ok')]
            if blocked:
                reply = ('I could not add that — it breaks a rule on your profile '
                         '(diet, allergen, budget or a closed restaurant). '
                         'Tell me a different dish and I will find an eligible option.')
            elif self.preview:
                reply = 'Your order preview is ready — please review and approve it.'
            elif self.cart and self.cart.get('items'):
                reply = 'Added to your cart. Say review my order when you are ready.'
        return {'reply': reply or 'Please clarify what you would like to order.',
                'trace': self.trace, 'cart': self.cart, 'preview': self.preview,
                'usage': self.usage if self.usage_available else None}


def is_rate_limit_error(exc: BaseException) -> bool:
    """True for Gemini quota/overload failures worth a Groq fallback retry."""
    for attr in ('status_code', 'code'):
        if getattr(exc, attr, None) in (429, 503):
            return True
    text = f'{type(exc).__name__}: {exc}'.lower()
    return any(marker in text for marker in (
        '429', 'resource_exhausted', 'resource exhausted', 'rate limit',
        'rate_limit', 'quota', '503', 'unavailable', 'high demand',
        'overloaded',
    ))


MUTATION_TOOLS = frozenset({'add_to_cart', 'preview_order'})


async def _run_once(token, user_id, sessions, message, *, emit, memory,
                    model_override=None):
    from google.adk.runners import Runner
    from google.adk.agents.run_config import RunConfig
    from google.genai import types
    agent, toolsets = create_genie_agent(token, allow_order=False, memory=memory,
                                         model_override=model_override)
    runner = Runner(app_name=APP_NAME, agent=agent, session_service=sessions)
    result = TurnResult()
    try:
        session = await sessions.get_session(app_name=APP_NAME, user_id=user_id, session_id='default')
        if session is None:
            session = await sessions.create_session(app_name=APP_NAME, user_id=user_id, session_id='default')
        stream = runner.run_async(user_id=user_id, session_id=session.id,
                                  new_message=types.Content(role='user', parts=[types.Part(text=message)]),
                                  run_config=RunConfig(max_llm_calls=8))
        async with aclosing(stream) as events:
            async for event in events:
                previous = len(result.trace)
                previous_cart = result.cart
                result.consume(event)
                if emit:
                    for entry in result.trace[previous:]:
                        await emit('tool', entry)
                    if result.cart is not None and result.cart is not previous_cart:
                        await emit('cart', result.cart)
        return result
    except BaseException as exc:
        # Carry the partial trace so the caller can refuse an unsafe retry.
        exc.partial_trace = result.trace
        raise
    finally:
        for toolset in toolsets:
            await toolset.close()


async def run_adk_turn(token, user_id, sessions, message, *, emit=None, memory=None):
    """Gemini primary; one Groq retry only on rate-limit/overload.

    The retry is refused if the failed turn already mutated the cart or
    created a preview, so a fallback can never double-add items. Guardrails
    live in the MCP tools, so they hold identically on either provider.
    """
    try:
        result = await _run_once(token, user_id, sessions, message,
                                 emit=emit, memory=memory)
        out = result.output()
        out['model_provider'] = 'gemini'
        return out
    except Exception as exc:
        fallback = fallback_model()
        mutated = any(entry.get('tool') in MUTATION_TOOLS
                      for entry in getattr(exc, 'partial_trace', []))
        if not fallback or mutated or not is_rate_limit_error(exc):
            raise
        log.warning('Gemini rate-limited; retrying turn on Groq fallback %s', fallback)
        result = await _run_once(token, user_id, sessions, message,
                                 emit=emit, memory=memory,
                                 model_override=fallback)
        out = result.output()
        out['model_provider'] = 'groq-fallback'
        return out


async def place_via_mcp(token, confirmation_id):
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport
    url, _, headers = connection_settings(token)
    async with Client(StreamableHttpTransport(url=url, headers=headers)) as client:
        result = await client.call_tool('place_order', {'confirmation_id': confirmation_id})
        data = validate_output('place_order', result.structured_content)
        return data


class GenieRuntime:
    def __init__(self, sessions=None, run_turn=run_adk_turn, place=place_via_mcp, state=None):
        self.sessions = sessions
        self.run_turn = run_turn
        self.place = place
        self.state = state if state is not None else GenieState(service.store.engine)
        self.locks = [asyncio.Lock() for _ in range(64)]

    def lock(self, user_id):
        return self.locks[hash(user_id) % len(self.locks)]

    async def chat(self, token, user_id, message, *, emit=None):
        async with self.lock(user_id):
            await run_in_threadpool(self.state.clear, user_id)
            if self.sessions is None:
                from google.adk.sessions import DatabaseSessionService
                self.sessions = DatabaseSessionService(db_url=session_url(self.state.engine))
            start = time.monotonic()
            expiry = time.time() + 240
            memory = await run_in_threadpool(self.state.recall, user_id)
            out = await asyncio.wait_for(self.run_turn(token, user_id, self.sessions, message,
                                                       emit=emit, memory=memory), 60)
            preview = out.get('preview')
            if preview:
                await run_in_threadpool(self.state.arm, user_id, preview, expiry)
            out['latency_ms'] = round((time.monotonic() - start) * 1000)
            return out

    async def approve(self, token, user_id, confirmation_id):
        async with self.lock(user_id):
            preview = await run_in_threadpool(self.state.consume, user_id, confirmation_id)
            if preview is None:
                return {'error': 'approval_required', 'message': 'Preview the order in Genie again.'}
            order = validate_output('place_order', await asyncio.wait_for(self.place(token, confirmation_id), 30))
            if 'order_id' in order:
                try:
                    await run_in_threadpool(self.state.remember, user_id, preview, order)
                except Exception:
                    # The order was already placed; a memory write failure is not an order failure.
                    log.warning('Order receipt memory write failed')
            return order


runtime = GenieRuntime()
