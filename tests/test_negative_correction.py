"""Correction + negative queries (Rohan screenshot, 27 Dec 2026).

"I want to order for my friend she live in Bangalore" answered
Delhi (Bangalore alias missing, profile-city fallback), then
"I said banglore" got the generic clarify. Negative asks were
inverted: "no spicy" served spicy cards, "nahi chahiye sweet"
served sweets. Corrections/exclusions must continue the
conversation, never clarify, never serve the refused thing.
"""
import asyncio
import uuid

from backend.app import auth, langgraph_runtime, service
from backend.app.profiles import Profile

CLARIFY = 'what are you craving'


def _runtime(city='Delhi'):
    token = auth.signup(
        service.store, f'neg-{uuid.uuid4().hex[:8]}@example.com',
        'test-password-123',
        Profile(name='Rohan', city=city).model_dump())
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'LLM FALLBACK', 'suggestions': [],
                'cart': None, 'preview': None, 'trace': [],
                'usage': None, 'model_provider': 'test'}

    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=model_turn)
    return runtime, token, user, calls


def test_bangalore_alias_and_correction_routing():
    assert service.city_in_message(
        'I want to order for my friend she live in Bangalore'
    ) == 'Bengaluru'
    assert service.city_correction('I said banglore') == {
        'city': 'Bengaluru'}
    assert service.city_correction('no, Bangalore') == {
        'city': 'Bengaluru'}
    assert service.city_correction('not Delhi') == {
        'not_city': 'Delhi'}
    assert service.city_command('no i am in bangalore') == 'Bengaluru'
    for message in ('I said banglore', 'no, Bangalore', 'not Delhi'):
        route = service.classify_intent(message)
        assert route['intent'] == 'correction', (message, route)
    # Bare city is not a correction (address/modifier territory).
    assert service.city_correction('Bangalore') is None


def test_negative_routing_never_inverts():
    cases = {
        'no spicy food': 'spicy',
        "I don't want biryani": 'Biryani',
        'no peanut': 'peanut',
        'nahi chahiye sweet': 'sweet',
        'sweet nahi chahiye': 'sweet',
        'without onion kuch hai?': 'onion',
    }
    for message, excluded in cases.items():
        route = service.classify_intent(message)
        # Allergen exclusion routes as a restriction modifier;
        # category/dish/ingredient exclusion as negative. Neither
        # may fall through to unclear/clarify or inverted food.
        assert route['intent'] in ('negative', 'modifier'), \
            (message, route)
        assert route['negative']['excluded'] == excluded, message
    # Positive ask with a side exclusion keeps its normal route.
    assert service.negative_query('sweet without peanut') is None
    assert service.classify_intent('methai')['intent'] == 'food'


def test_screenshot_flow_friend_bangalore_then_correction():
    runtime, token, user, calls = _runtime('Delhi')

    async def scenario():
        out = await runtime.chat(token, user['id'], 'Hy')
        out = await runtime.chat(
            token, user['id'],
            'I want to order for my friend she live in Bangalore')
        assert 'Bengaluru' in out['reply'], out
        assert 'Delhi' not in out['reply'], out
        out = await runtime.chat(token, user['id'], 'I said banglore')
        assert 'Bengaluru' in out['reply'], out
        assert CLARIFY not in out['reply'], out
        # Friend's city drives the next search; taste city untouched.
        out = await runtime.chat(token, user['id'], 'methai')
        assert out['suggestions'], out
        assert all(s.get('city') == 'Bengaluru'
                   for s in out['suggestions']), out['suggestions']
        assert service.store.user_for_token(token)['city'] == 'Delhi'
        assert calls == []

    asyncio.run(scenario())


def test_standalone_corrections_continue_not_clarify():
    async def one(message, fragment):
        runtime, token, user, calls = _runtime('Delhi')
        out = await runtime.chat(token, user['id'], message)
        assert fragment in out['reply'], (message, out)
        assert CLARIFY not in out['reply'], (message, out)
        assert calls == []

    asyncio.run(one('I said banglore', 'Bengaluru'))
    asyncio.run(one('no, Bangalore', 'Bengaluru'))
    asyncio.run(one('not Delhi', 'not Delhi'))


def test_negative_battery_alternatives_exclude_refused():
    async def scenario():
        runtime, token, user, calls = _runtime('Delhi')
        out = await runtime.chat(token, user['id'], 'no spicy food')
        assert 'no spicy' in out['reply'], out
        assert out['suggestions'], out
        assert all(s['name'].split(' (')[0] not in service.SPICY_BASES
                   for s in out['suggestions']), out['suggestions']

        out = await runtime.chat(
            token, user['id'], "I don't want biryani")
        assert 'no Biryani' in out['reply'], out
        assert all('biryani' not in s['name'].casefold()
                   for s in out['suggestions']), out

        out = await runtime.chat(token, user['id'], 'no peanut')
        assert 'no peanut' in out['reply'], out
        assert out['suggestions'], out
        assert all('peanut' not in s['name'].casefold()
                   for s in out['suggestions']), out

        out = await runtime.chat(token, user['id'],
                                 'nahi chahiye sweet')
        assert 'sweet nahi' in out['reply'], out
        assert all(s['name'].split(' (')[0]
                   not in service.DESSERT_BASES
                   for s in out['suggestions']), out['suggestions']

        out = await runtime.chat(token, user['id'],
                                 'without onion kuch hai?')
        assert 'onion' in out['reply'], out
        assert CLARIFY not in out['reply'], out
        # Honest: no ingredient data, no onion-free claim.
        assert 'ingredient' in out['reply'], out
        assert calls == []

    asyncio.run(scenario())


def test_in_context_negative_replaces_previous_ask():
    async def scenario():
        runtime, token, user, calls = _runtime('Delhi')
        out = await runtime.chat(token, user['id'], 'spicy under 200')
        assert out['suggestions'], out
        out = await runtime.chat(token, user['id'], 'no spicy food')
        assert 'no spicy' in out['reply'], out
        assert all(s['name'].split(' (')[0] not in service.SPICY_BASES
                   for s in out['suggestions']), out['suggestions']
        out = await runtime.chat(token, user['id'], 'methai')
        assert out['suggestions'], out
        out = await runtime.chat(token, user['id'],
                                 'nahi chahiye sweet')
        assert all(s['name'].split(' (')[0]
                   not in service.DESSERT_BASES
                   for s in out['suggestions']), out['suggestions']
        assert calls == []

    asyncio.run(scenario())


def test_clarify_rotates_within_session():
    async def scenario():
        runtime, token, user, calls = _runtime('Delhi')
        replies = []
        for message in ('zorblax flibber', 'asdfgh', 'qwerty zxcv'):
            out = await runtime.chat(token, user['id'], message)
            replies.append(out['reply'])
        assert len(set(replies)) == 3, replies

    asyncio.run(scenario())
