"""Unclear query -> LLM (Groq primary, Gemini fallback) understands,
deterministic guardrails serve. Good query = normal process, no LLM.

The model only extracts structured intent; validate_llm_intent
rejects invented dishes/categories/cities, and cards/prices/safety
come from search_restaurants. Invalid/timeout/no key -> clarify,
zero cards.
"""
import asyncio
import json

import pytest

from backend.app import langgraph_runtime, service


class FakeModel:
    def __init__(self, payload=None, delay=0, error=None):
        self.payload, self.delay, self.error = payload, delay, error
        self.calls = 0

    async def ainvoke(self, prompt):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        text = self.payload if isinstance(self.payload, str) \
            else json.dumps(self.payload)
        return type('Reply', (), {'content': text})()


def runtime_with(factories):
    async def model_turn(*args, **kwargs):
        return {'reply': 'agent should not run', 'suggestions': []}
    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=model_turn)
    runtime.intent_model_factories = factories
    return runtime


def user(city='Delhi'):
    token = service.store.create_user(
        {'name': 'Intent Test', 'diet': 'nonveg', 'allergens': [],
         'budget': 1000000, 'city': city})
    return token, service.store.user_for_token(token)


def test_validate_llm_intent():
    ok = service.validate_llm_intent(
        {'kind': 'food', 'dish': 'dosha', 'category': '', 'city': '',
         'budget': None, 'diet': '', 'allergens': []})
    assert ok['query'] == 'dosa'  # typo understood, catalog dish
    assert service.validate_llm_intent(
        {'kind': 'food', 'category': 'spicy'})['query'] == 'spicy'
    # Invented dish / category / city / budget / diet / allergen.
    for bad in ({'kind': 'food', 'dish': 'zorblax supreme'},
                {'kind': 'food', 'category': 'italian'},
                {'kind': 'food', 'category': 'spicy', 'city': 'Goa'},
                {'kind': 'food', 'category': 'spicy', 'budget': 5},
                {'kind': 'food', 'category': 'spicy', 'diet': 'keto'},
                {'kind': 'food', 'category': 'spicy',
                 'allergens': ['magic']},
                {'kind': 'unclear'}, {'kind': 'food'}, 'nope', None):
        assert service.validate_llm_intent(bad) is None, bad


def test_confident_query_never_calls_llm():
    token, profile = user()
    groq = FakeModel({'kind': 'food', 'category': 'sweet'})
    runtime = runtime_with([('groq', lambda: groq)])

    async def scenario():
        # Good queries: normal deterministic process.
        for message in ('kuch chatpata sa', 'kuch halka sa',
                        'dosha khane ka mn h', 'methai'):
            out = await runtime.chat(token, profile['id'], message)
            assert 'intent_source' not in out, message
        assert groq.calls == 0
    asyncio.run(scenario())


def test_unclear_groq_primary_serves_deterministic_cards():
    token, profile = user()
    groq = FakeModel({'kind': 'food', 'dish': '', 'category': 'spicy',
                      'city': '', 'budget': 100, 'diet': '',
                      'allergens': []})
    gemini = FakeModel({'kind': 'food', 'category': 'sweet'})
    runtime = runtime_with(
        [('groq', lambda: groq), ('gemini', lambda: gemini)])

    async def scenario():
        out = await runtime.chat(
            token, profile['id'], 'kuch accha sa khila do')
        assert out['intent_source'] == 'llm'
        assert out['intent_provider'] == 'groq'
        assert out['llm_latency_ms'] >= 0
        assert out['suggestions'], out['reply']
        desserts = {'Gulab Jamun', 'Rasmalai', 'Fruit Custard',
                    'Chocolate Brownie', 'Peanut Chikki'}
        for dish in out['suggestions']:
            assert dish['name'].split(' (')[0] not in desserts
            assert dish['price'] <= 100  # budget guardrail in code
        assert groq.calls == 1 and gemini.calls == 0
        # Repeat is session-cached: no second LLM call.
        again = await runtime.chat(
            token, profile['id'], 'kuch accha sa khila do')
        assert again['suggestions'] and groq.calls == 1
        # Context merge still works on the LLM ask.
        merged = await runtime.chat(token, profile['id'], 'under 100')
        assert merged['suggestions']
    asyncio.run(scenario())


def test_groq_failure_falls_back_to_gemini():
    token, profile = user(city='Chennai')
    groq = FakeModel(error=RuntimeError('groq down'))
    gemini = FakeModel({'kind': 'food', 'dish': 'dosa', 'category': '',
                        'city': '', 'budget': None, 'diet': '',
                        'allergens': []})
    runtime = runtime_with(
        [('groq', lambda: groq), ('gemini', lambda: gemini)])

    async def scenario():
        out = await runtime.chat(
            token, profile['id'], 'pet bharne wala kuch hai')
        assert out['intent_provider'] == 'gemini'
        assert out['suggestions'], out['reply']
        assert all('dosa' in d['name'].casefold()
                   for d in out['suggestions'])
    asyncio.run(scenario())


def test_invalid_and_timeout_clarify_zero_cards(monkeypatch):
    token, profile = user()
    invalid = FakeModel({'kind': 'food', 'dish': 'zorblax supreme'})
    runtime = runtime_with([('groq', lambda: invalid)])

    async def scenario():
        out = await runtime.chat(
            token, profile['id'], 'kuch accha sa khila do')
        assert out['suggestions'] == []
        # Clarify variants rotate with a random start per session,
        # so accept any of the Hinglish clarify phrasings.
        assert any(word in out['reply'] for word in
                   ('craving', 'khana', 'Meetha', 'bataiye',
                    'samajh nahi aaya', 'Budget bata')), \
            out['reply']
    asyncio.run(scenario())

    monkeypatch.setenv('GENIE_INTENT_TIMEOUT', '0.05')
    slow = FakeModel({'kind': 'food', 'category': 'spicy'}, delay=1)
    runtime = runtime_with([('groq', lambda: slow)])

    async def timeout_scenario():
        out = await runtime.chat(
            token, profile['id'], 'kuch thanda thanda sa')
        assert out['suggestions'] == []
    asyncio.run(timeout_scenario())


def test_no_key_no_factories_clarifies(monkeypatch):
    for var in ('GROQ_API_KEY', 'GOOGLE_API_KEY', 'GEMINI_API_KEY'):
        monkeypatch.delenv(var, raising=False)
    token, profile = user()
    async def model_turn(*args, **kwargs):
        return {'reply': 'agent should not run', 'suggestions': []}
    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=model_turn)
    assert runtime._intent_factories() == []

    async def scenario():
        out = await runtime.chat(
            token, profile['id'], 'kuch accha sa khila do')
        assert out['suggestions'] == []
    asyncio.run(scenario())
