"""Genie runtime: LangGraph plans, MCP executes, explicit UI approval commits.

Conversation history lives in a LangGraph checkpointer (in-process
MemorySaver; approvals and episodic memory stay durable in SQL). One API
worker for turn serialization.
"""
import asyncio
import hashlib
import json
import logging
import re
import time
from .langgraph_agent import (
    build_graph, build_model, connection_settings, fallback_model,
    get_mcp_tools, parse_tool_content, DISCOVERY_TOOLS,
)
from .mcp_contract import validate_output
from .genie_state import GenieState
from . import service
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)


def tool_payload(name, content, artifact=None):
    """Accept only validated structured MCP output, not free-form model text.

    Agent-layer tools return trimmed content for the model plus the full
    MCP payload as the artifact; validate the full payload.
    """
    data = artifact if isinstance(artifact, dict) else parse_tool_content(content)
    if not isinstance(data, dict) or data.get('isError') or data.get('is_error'):
        return None
    try:
        return validate_output(name, data)
    except (ValueError, TypeError, KeyError):
        return None


def _message_text(message) -> str:
    content = getattr(message, 'content', '')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(block.get('text', '') for block in content
                       if isinstance(block, dict) and block.get('type') == 'text')
    return ''


HINGLISH_MARKERS = frozenset(
    'bhai mujhe chahiye khila kuch accha kar do nahi hai ke andar bina '
    'wala wali dost meetha khana order isko kitne merko dijiye krunga kra kha resturant upper nhi ander btaon hogi ye'.split())


def _allergen_blocks(reasons):
    """[(dish_name, allergen)] from exact guardrail reason strings."""
    out = []
    for reason in reasons:
        m = re.match(r'(.+?) contains your allergen: ([^.]+)\.', reason or '')
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def _suggestions_from_search(result, limit=6):
    """Photo-card payload from a validated search result.

    Round-robin across restaurants and one card per base dish: the UI
    gallery must show variety, not the same dish in three variants.
    Only validated tool output reaches here, never model text.
    """
    suggestions, seen_base = [], set()
    restaurants = result.get('restaurants') or []
    for index in range(3):
        for restaurant in restaurants:
            recommended = restaurant.get('recommended_dishes') or []
            if index >= len(recommended):
                continue
            dish = recommended[index]
            base = (dish.get('name') or '').split(' (')[0].casefold()
            if not base or base in seen_base:
                continue
            seen_base.add(base)
            suggestions.append({
                **{key: dish.get(key) for key in (
                    'id', 'restaurant_id', 'name', 'price', 'calories_kcal',
                    'protein_g', 'rating', 'eta_min', 'veg_type',
                    'jain_friendly', 'eligible')},
                'restaurant_name': restaurant.get('name'),
                'cuisine': restaurant.get('cuisine'),
                'city': restaurant.get('city'),
                'distance_km': restaurant.get('distance_km'),
                'travel_minutes': restaurant.get('travel_minutes'),
            })
            if len(suggestions) >= limit:
                return suggestions
    return suggestions


def detect_language(message=''):
    words = set(re.findall(r'[a-z]+', (message or '').casefold()))
    return 'hinglish' if len(HINGLISH_MARKERS & words) >= 2 else 'english'


class TurnResult:
    """Accumulates one graph turn into the frontend/evals output contract."""

    def __init__(self, user_message=''):
        self.user_message = user_message or ''
        self.blocked_reasons = []
        self.search_terms = ''
        self.trace = []
        self.reply = ''
        self.cart = None
        self.preview = None
        self.suggestions = []
        self.usage = {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0}
        self.usage_available = False

    def consume(self, message):
        kind = getattr(message, 'type', '')
        if kind == 'ai':
            for call in getattr(message, 'tool_calls', None) or []:
                name = call.get('name')
                if name == 'search_restaurants':
                    args = call.get('args') or {}
                    self.search_terms += ' ' + ' '.join(
                        str(args.get(k) or '') for k in ('query', 'cuisine'))
                if name not in DISCOVERY_TOOLS:
                    raise RuntimeError('Unexpected agent tool')
                self.trace.append({'tool': name, 'stage': 'call'})
                # A potential mutation or new preview invalidates any previous preview.
                if name in ('add_to_cart', 'preview_order'):
                    self.preview = None
            usage = getattr(message, 'usage_metadata', None)
            if usage:
                self.usage_available = True
                for key in self.usage:
                    self.usage[key] += usage.get(key, 0) or 0
            text = _message_text(message)
            if text and not getattr(message, 'tool_calls', None):
                self.reply = text
        elif kind == 'tool':
            name = getattr(message, 'name', '')
            if name not in DISCOVERY_TOOLS:
                raise RuntimeError('Unexpected tool response')
            result = None
            if getattr(message, 'status', 'success') != 'error':
                result = tool_payload(name, message.content,
                                      getattr(message, 'artifact', None))
            ok = result is not None and 'error' not in result
            self.trace.append({'tool': name, 'stage': 'result', 'ok': ok,
                               **({'error': result['error']} if result and 'error' in result else {})})
            if result:
                for match in result.get('blocked_matches') or []:
                    if match.get('reason'):
                        self.blocked_reasons.append(match['reason'])
                if result.get('error') == 'guardrail_blocked' and result.get('message'):
                    self.blocked_reasons.append(result['message'])
            if ok and name == 'search_restaurants':
                found = _suggestions_from_search(result)
                if found:
                    self.suggestions = found
            if ok and name in ('add_to_cart', 'view_cart', 'preview_order'):
                self.cart = {k: result[k] for k in ('restaurant_id', 'items', 'total', 'total_calories_kcal')}
            if ok and name == 'preview_order' and result['within_budget']:
                self.preview = result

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
        if (self.suggestions and not self.preview
                and not (self.cart and self.cart.get('items'))
                and reply and ('\n-' in reply or len(reply) > 220)
                and 'allergen' not in reply.casefold()):
            # Cards carry the options; a long text list duplicates them and
            # was the exact failure in the user video.
            hinglish = len(HINGLISH_MARKERS & set(
                re.findall(r'[a-z]+', self.user_message.casefold()))) >= 2
            reply = ('Yeh kuch tasty options hain — cards me dekhiye, '
                     'jo pasand aaye use tap kijiye.'
                     if hinglish else
                     'Here are tasty options for you — tap a card to order.')
        # Safety wording is code-checked, not left to the model: if a dish
        # was blocked for an allergen and the reply never names it, append
        # one templated human line (Hinglish variant for Hinglish input).
        blocks = _allergen_blocks(self.blocked_reasons)
        if not blocks and reply and not self.preview:
            # No blocked dish surfaced (e.g. cuisine absent in this city),
            # but the user named an allergy: still name it, never hide
            # behind a bare "unavailable".
            msg = self.user_message.casefold()
            if 'allerg' in msg:
                for allergen in ('peanut', 'soy', 'egg', 'dairy', 'gluten',
                                 'tree_nut', 'tree nut', 'shellfish'):
                    if allergen in msg and allergen not in reply.casefold():
                        blocks = [('That', allergen)]
                        break
        if blocks and reply:
            lowered = reply.casefold()
            context = (self.user_message + ' ' + self.search_terms).casefold()
            relevant = [(dish, allergen) for dish, allergen in blocks
                        if allergen.casefold() in context
                        or dish.casefold().split(' (')[0] in context
                        or any(w in context for w in
                               dish.casefold().split() if len(w) > 3)]
            missing = [(dish, allergen) for dish, allergen in relevant
                       if allergen.casefold() not in lowered
                       or 'allergen' not in lowered]
            if missing:
                dish, allergen = missing[0]
                hinglish = len(HINGLISH_MARKERS & set(
                    re.findall(r'[a-z]+', self.user_message.casefold()))) >= 2
                line = (f"Note: {dish} me aapka allergen hai: {allergen}, "
                        f"isliye maine use add nahi kiya."
                        if hinglish else
                        f"Note: {dish} contains your allergen: {allergen}, "
                        f"so I did not add it.")
                reply = f"{reply.rstrip()} {line}"
        return {'reply': reply or 'Please clarify what you would like to order.',
                'trace': self.trace, 'cart': self.cart, 'preview': self.preview,
                # Cards belong to browsing turns; a preview gets the review
                # card instead of a competing gallery.
                'suggestions': [] if self.preview else self.suggestions,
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


async def _run_once(token, user_id, checkpointer, message, *, emit, memory,
                    model_override=None, location=None):
    from langchain_core.messages import HumanMessage
    def _scope():
        try:
            profile = service.store.user_for_token(token) or {}
        except Exception:
            profile = {}
        taste = {k: profile.get(k) for k in
                 ('diet', 'allergens', 'budget', 'city', '_budget_override')}
        taste['location'] = ([round(location[0], 3), round(location[1], 3)]
                             if location else None)
        return hashlib.sha256(json.dumps(
            [str(user_id), taste], sort_keys=True, default=str
        ).encode()).hexdigest()
    tools, _ = await get_mcp_tools(token, await run_in_threadpool(_scope), message, location)
    if model_override:
        model = build_model(model_override, provider='groq')
    else:
        _, model_name, _ = connection_settings(token)
        model = build_model(model_name)
    graph = build_graph(model, tools, memory=memory, checkpointer=checkpointer)
    result = TurnResult(message)
    config = {'configurable': {'thread_id': str(user_id)},
              'recursion_limit': 40}
    try:
        async for update in graph.astream(
                {'messages': [HumanMessage(content=message)], 'steps': 0},
                config=config, stream_mode='updates'):
            for node_output in update.values():
                if not isinstance(node_output, dict):
                    continue
                for msg in node_output.get('messages') or []:
                    previous = len(result.trace)
                    previous_cart = result.cart
                    result.consume(msg)
                    if emit:
                        for entry in result.trace[previous:]:
                            # Frontend status line listens for stage 'start'.
                            await emit('tool', {**entry, 'stage': 'start'}
                                       if entry['stage'] == 'call' else entry)
                        if result.cart is not None and result.cart is not previous_cart:
                            await emit('cart', result.cart)
        return result
    except BaseException as exc:
        # Carry the partial trace so the caller can refuse an unsafe retry.
        exc.partial_trace = result.trace
        raise


async def run_langgraph_turn(token, user_id, checkpointer, message, *,
                             emit=None, memory=None, location=None):
    """Gemini primary; one Groq retry only on rate-limit/overload.

    The retry is refused if the failed turn already mutated the cart or
    created a preview, so a fallback can never double-add items. Guardrails
    live in the MCP tools, so they hold identically on either provider.
    """
    try:
        result = await _run_once(token, user_id, checkpointer, message,
                                 emit=emit, memory=memory, location=location)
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
        result = await _run_once(token, user_id, checkpointer, message,
                                 emit=emit, memory=memory, location=location,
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
    def __init__(self, checkpointer=None, run_turn=run_langgraph_turn,
                 place=place_via_mcp, state=None):
        self.checkpointer = checkpointer
        self.run_turn = run_turn
        self.place = place
        self.state = state if state is not None else GenieState(service.store.engine)
        self.locks = [asyncio.Lock() for _ in range(64)]
        self.session_state = {}

    def lock(self, user_id):
        return self.locks[hash(user_id) % len(self.locks)]

    async def chat(self, token, user_id, message, *, emit=None, location=None):
        async with self.lock(user_id):
            await run_in_threadpool(self.state.clear, user_id)
            if self.checkpointer is None:
                from langgraph.checkpoint.memory import MemorySaver
                self.checkpointer = MemorySaver()
            start = time.monotonic()
            expiry = time.time() + 240
            receipt = await run_in_threadpool(self.state.recall, user_id)
            # UI COD/QR orders bypass chat approval, so receipt memory can
            # be empty/stale. The orders table is ground truth either way.
            latest = await run_in_threadpool(
                service.latest_order, {'id': user_id})
            profile = await run_in_threadpool(
                service.store.user_for_token, token) or {'id': user_id}
            try:
                cart = await run_in_threadpool(service.view_cart, profile)
            except Exception:
                cart = None
            session = self.session_state.setdefault(user_id, {
                'recent_turns': [], 'last_search': None, 'cart': None,
                'language': None})
            language = detect_language(message)
            # Structured context every turn, on top of LangGraph history:
            # references like "isko", "ye restaurant", "upper order" and
            # "order id" resolve from this state, not model guessing.
            memory = {
                'taste_profile': {k: profile.get(k) for k in
                                  ('name', 'diet', 'allergens', 'budget',
                                   'city')},
                'language': {'latest': language,
                             'previous': session.get('language')},
                'recent_turns': session.get('recent_turns', [])[-6:],
                'last_search': session.get('last_search'),
                'cart': cart or session.get('cart'),
                'last_placed_order': latest.get('order'),
                'receipt': receipt,
                'location': ('current_location' if location else
                             'profile_or_city_centre'),
            }
            import inspect as _inspect
            _params = _inspect.signature(self.run_turn).parameters
            _extra = ({'location': location}
                      if 'location' in _params or any(
                          p.kind is _inspect.Parameter.VAR_KEYWORD
                          for p in _params.values()) else {})
            out = await asyncio.wait_for(
                self.run_turn(token, user_id, self.checkpointer, message,
                              emit=emit, memory=memory, **_extra), 60)
            session['language'] = language
            session['recent_turns'] = (
                session.get('recent_turns', []) + [
                    {'role': 'user', 'text': message[:300]},
                    {'role': 'assistant',
                     'text': (out.get('reply') or '')[:300]}])[-12:]
            if out.get('suggestions'):
                session['last_search'] = {
                    'query': message, 'suggestions': out['suggestions']}
            if out.get('cart') is not None:
                session['cart'] = out['cart']
            elif cart is not None:
                session['cart'] = cart
            preview = out.get('preview')
            if preview:
                await run_in_threadpool(self.state.arm, user_id, preview, expiry)
            out['latency_ms'] = round((time.monotonic() - start) * 1000)
            return out

    async def approve(self, token, user_id, confirmation_id,
                      address_id=None):
        async with self.lock(user_id):
            # The API layer requires a saved delivery address for UI
            # approval; validate it before consuming the confirmation.
            user = {'id': user_id}
            address = None
            if address_id:
                address = await run_in_threadpool(
                    service.store.address_for, user, address_id)
                if not address:
                    return {'error': 'address_required',
                            'message': 'Add a delivery address before placing the order.'}
            preview = await run_in_threadpool(self.state.consume, user_id, confirmation_id)
            if preview is None:
                return {'error': 'approval_required', 'message': 'Preview the order in Genie again.'}
            order = validate_output('place_order', await asyncio.wait_for(self.place(token, confirmation_id), 30))
            if 'order_id' in order and address_id:
                attached = await run_in_threadpool(
                    service.attach_delivery_address, user,
                    order['order_id'], address_id)
                order = {**order, 'delivery_address': attached or address}
                try:
                    status = await run_in_threadpool(
                        service.order_status, user, order['order_id'])
                    order = {**order, **{k: status[k] for k in (
                        'restaurant_id', 'restaurant_name', 'distance_km',
                        'travel_minutes', 'eta_min', 'remaining_eta_min',
                        'estimated_delivery_at') if k in status}}
                except Exception:
                    pass  # estimate is display-only; order already placed
            if 'order_id' in order:
                session = self.session_state.setdefault(user_id, {})
                session['cart'] = {'restaurant_id': None, 'items': [],
                                   'total': 0, 'total_calories_kcal': 0}
                session['last_placed_order'] = {
                    **order, 'items': preview.get('items', [])}
                try:
                    await run_in_threadpool(self.state.remember, user_id, preview, order)
                except Exception:
                    # The order was already placed; a memory write failure is not an order failure.
                    log.warning('Order receipt memory write failed')
            return order


runtime = GenieRuntime()
