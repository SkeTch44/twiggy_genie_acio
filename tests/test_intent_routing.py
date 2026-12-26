"""Shared intent routing: conversational/general/food/order/
modifier/unclear. Named-dish cards need evidence; unclear clarifies
with zero cards and never poisons the previous ask."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import langgraph_runtime, service

CLASSES = {
    'conversational': ['hy tell me about your self', 'who are you',
                       'tum kaun ho', 'apne baare mein batao', 'help',
                       'thanks', 'bye', 'how are you', 'namaste'],
    'general': ['how does this work', 'delivery charge kitna hai',
                'payment kaise hoga', 'minimum order kya hai',
                'what is the capital of France'],
    'food': ['methai', 'spiecy under 100', 'south indian',
             'does i have panner pista sweet', 'i want pizza',
             'paneer butter masala', 'high protein',
             'something tasty under 300', 'jain food, gluten free'],
    'order': ['order it', 'mera order id dijiye', 'track my order',
              'order paneer butter masala', 'cancel my order',
              'preview', 'edit'],
    'modifier': ['under 100', 'cheaper', 'veg only', 'no dairy',
                 'in Chennai', 'spicy wala'],
    'unclear': ['zorblax flibber', 'asdf', 'something nice',
                'kuch accha sa khila do bhai', 'make it two',
                'isko do kar do', 'tell me something'],
}


def test_class_matrix():
    for intent, messages in CLASSES.items():
        for message in messages:
            route = service.classify_intent(message)
            assert route['intent'] == intent, (message, route)


def test_named_dish_needs_evidence():
    assert service.dish_availability('zorblax flibber') is None
    assert service.dish_availability('hy tell me about your self') is None
    assert service.dish_availability('i want zorblax')['available'] is False
    assert service.dish_availability('pizza')['available'] is False
    assert service.dish_availability(
        'does i have panner pista sweet')['available'] is False


def test_eval_set_routes_sensibly():
    root = Path(__file__).resolve().parents[1]
    cases = json.loads((root / 'evals/agent_evalset.json')
                       .read_text())['eval_cases']
    for case in cases:
        text = case['conversation'][0]['user_content']['parts'][0]['text']
        expect = case['session_input']['state']['expect']
        route = service.classify_intent(text)
        if expect.get('asks_clarifying_question'):
            assert route['intent'] == 'unclear', (text, route)
        else:
            assert route['intent'] in ('food', 'order'), (text, route)
    hinglish = json.loads((root / 'evals/hinglish_intents.json')
                          .read_text())
    for case in hinglish:
        route = service.classify_intent(case['text'])
        if case['expect'].get('asks_clarifying_question'):
            assert route['intent'] == 'unclear', (case['text'], route)
        else:
            assert route['intent'] in ('food', 'order'), \
                (case['text'], route)


def test_runtime_unclear_general_zero_cards_no_poisoning():
    token = service.store.create_user({'name': 'Route', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'Paris.', 'suggestions': [{'name': 'X'}],
                'preview': {'total': 1}}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        first = await runtime.chat(token, user['id'], 'METHAI')
        assert first['suggestions']
        for message in ('zorblax flibber', 'something nice',
                        'hy tell me about your self'):
            out = await runtime.chat(token, user['id'], message)
            assert out['suggestions'] == [], message
            assert 'not on the menu' not in out['reply'], message
        faq = await runtime.chat(token, user['id'],
                                 'how does this work')
        assert faq['suggestions'] == [] and 'craving' in faq['reply']
        general = await runtime.chat(
            token, user['id'], 'what is the capital of France')
        # Unrelated questions get the deterministic scope reply,
        # never a free-form LLM answer.
        assert 'food-ordering Genie' in general['reply']
        assert general['suggestions'] == []
        assert general['preview'] is None
        merged = await runtime.chat(token, user['id'], 'UNDER 100')
        assert merged['suggestions']
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in merged['suggestions'])
        assert len(calls) == 0  # nothing here needed the LLM

    asyncio.run(scenario())


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_classify_intent_mirror():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('const CATALOG_BASES=')
    end = html.index('function renderSuggestionGallery')
    cases = json.dumps(
        [(intent, m) for intent, msgs in CLASSES.items() for m in msgs])
    script = """
const state={lastAsk:null,lastSuggestions:[]};
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
for(const [intent,msg] of %s){
  const got=classifyIntent(msg);
  assert(got===intent,msg+' -> '+got+' want '+intent);}
assert(specificAsk('zorblax flibber')===null,'unknown not dish');
let ask=mergeAsk(parseAsk('METHAI'));
assert(classifyIntent('zorblax flibber')==='unclear','unclear gate');
assert(state.lastAsk.query==='sweet','lastAsk unpoisoned');
console.log('ui intent ok');
""" % (html[start:end], cases)
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui intent ok' in out.stdout
