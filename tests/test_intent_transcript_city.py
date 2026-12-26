"""Proper intent transcript: delivery partner, dosha craving, city
gaps, city commands/conflicts, availability yes/no.

Root classes, not one-off strings: Hinglish craving phrases, typo
fuzzy dish names, explicit city vs saved taste city, availability
questions answered from the dataset city, order-status questions.
"""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import address_chat, langgraph_runtime, service


def _runtime(city='Delhi'):
    token = service.store.create_user({'name': 'Rohan', 'city': city})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        raise AssertionError('deterministic path must not call the LLM')

    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=model_turn)
    return runtime, token, user, calls


def test_classify_matrix():
    cases = {
        'order': ['delivery partner kahan hai',
                  'delivery partner kab aayega',
                  'where is the delivery partner',
                  'rider kahan hai'],
        'profile': ['change my taste to delhi city',
                    'change city to Pune', 'meri city Chennai kar do',
                    'set my location to Mumbai'],
        'food': ['dosha khane ka mn h', 'i want dosha',
                 'dosa khane ka man hai', 'sweets hai?',
                 'methai hai?', 'sweet Hyderabad',
                 'sweet in Hyderabad'],
    }
    for intent, messages in cases.items():
        for message in messages:
            route = service.classify_intent(message)
            assert route['intent'] == intent, (message, route)
    assert service.city_command('change my taste to delhi city') == 'Delhi'
    assert service.dish_availability('dosha khane ka mn h')['query'] == 'dosa'
    assert service.dish_availability('sweets hai?') is None
    assert service.dish_availability('sweet Hyderabad') is None
    assert service.availability_question('sweets hai?')
    assert service.cities_with('sweet') == ['Delhi', 'Bengaluru', 'Pune']
    assert 'Delhi' not in service.cities_with('dosa')
    # City/status/food commands are never addresses asking for a phone.
    for message in ('change my taste to delhi city',
                    'delivery partner kahan hai', 'sweets hai?'):
        assert address_chat.parse_address(
            message, {'name': 'Rohan', 'city': 'Delhi'}) is None


def test_exact_transcript_city_conflict_yes():
    runtime, token, user, calls = _runtime('Delhi')

    async def scenario():
        out = await runtime.chat(token, user['id'],
                                 'delivery partner kahan hai')
        assert 'koi order place nahi' in out['reply']
        assert out['suggestions'] == []

        out = await runtime.chat(token, user['id'],
                                 'dosha khane ka mn h')
        assert 'Dosa Delhi me available nahi hai' in out['reply']
        assert 'Chennai' in out['reply']
        assert out['suggestions'] == []  # no unrelated closest cards

        # Different city mentioned: ask first, zero cards.
        out = await runtime.chat(token, user['id'], 'sweet Hyderabad')
        assert out['city_conflict'] == {
            'from': 'Delhi', 'to': 'Hyderabad', 'options': ['yes', 'no']}
        assert out['suggestions'] == []
        assert service.store.user_for_token(token)['city'] == 'Delhi'

        # Yes persists and continues the original request honestly.
        out = await runtime.chat(token, user['id'], 'yes')
        assert 'Sweet is not available in Hyderabad' in out['reply']
        assert out['suggestions'] == []
        assert service.store.user_for_token(token)['city'] == 'Hyderabad'

        out = await runtime.chat(token, user['id'], 'sweets hai?')
        assert 'available nahi hai' in out['reply']
        assert out['suggestions'] == []

        # Explicit command: direct change, no ask.
        out = await runtime.chat(token, user['id'],
                                 'change my taste to delhi city')
        assert 'city is now Delhi' in out['reply']
        assert 'city_conflict' not in out
        assert service.store.user_for_token(token)['city'] == 'Delhi'

        out = await runtime.chat(token, user['id'], 'sweet')
        assert out['suggestions']
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in out['suggestions'])

        out = await runtime.chat(token, user['id'], 'sweets hai?')
        assert out['reply'].startswith('Haan, sweet Delhi me hai:')
        assert out['suggestions']
        assert calls == []

    asyncio.run(scenario())


def test_city_conflict_no_keeps_taste_this_chat_only():
    runtime, token, user, calls = _runtime('Delhi')

    async def scenario():
        out = await runtime.chat(token, user['id'], 'sweet Hyderabad')
        assert out['city_conflict']['to'] == 'Hyderabad'
        out = await runtime.chat(token, user['id'], 'no')
        assert 'not available in Hyderabad' in out['reply']
        assert service.store.user_for_token(token)['city'] == 'Delhi'
        # This-chat choice: same city again does not re-ask.
        out = await runtime.chat(token, user['id'], 'sweet Hyderabad')
        assert 'city_conflict' not in out
        assert 'not available in Hyderabad' in out['reply']
        # Same city as taste: no ask, cards return.
        out = await runtime.chat(token, user['id'], 'sweet Delhi')
        assert 'city_conflict' not in out
        assert out['suggestions']
        assert calls == []

    asyncio.run(scenario())


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_mirror_intent_city():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('const CATALOG_BASES=')
    end = html.index('function renderSuggestionGallery')
    script = """
const state={lastAsk:null,lastSuggestions:[],profile:{city:'Delhi'}};
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
assert(classifyIntent('delivery partner kahan hai')==='order','partner');
assert(classifyIntent('change my taste to delhi city')==='profile',
  'city command');
assert(parseAsk('change my taste to delhi city').cityCommand==='Delhi',
  'city parse');
assert(parseAsk('dosha khane ka mn h').specific.query==='dosa','dosha');
assert(parseAsk('i want dosha').specific.query==='dosa','want dosha');
assert(parseAsk('sweet Hyderabad').city==='Hyderabad','bare city');
assert(parseAsk('sweets hai?').availability===true,'availability');
assert(parseAsk('sweets hai?').specific===null,'sweets not dish');
assert(parseAsk('sweet Delhi').city==='Delhi','same city parse');
console.log('ui intent city ok');
""" % html[start:end]
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui intent city ok' in out.stdout
