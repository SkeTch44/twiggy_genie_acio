"""Conversational intent: "hy tell me about your self" got dish cards.

Greeting/intro/help/thanks/bye are talk, not named dishes: short
Genie reply, zero cards, and last_ask untouched so "methai" ->
"hy tell me about your self" -> "under 100" still means sweets
under ₹100. Mixed food asks ("hi, sweet chahiye") stay food.
"""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import langgraph_runtime, service

CONVERSATIONAL = [
    'hy tell me about your self', 'hi', 'hello', 'hey genie',
    'namaste', 'who are you', 'tell me about yourself',
    'tell me about you', 'introduce yourself', 'what is your name',
    'what can you do', 'what do you do', 'help', 'help me',
    'thanks', 'thank you', 'thank you so much', 'bye', 'goodbye',
    'how are you', 'how are you doing',
    'tum kaun ho', 'aap kaun ho', 'apne baare mein batao',
    'apne bare me batao', 'tumhara naam kya hai',
    'tum kya kar sakte ho', 'kaise ho', 'kya haal hai',
    'shukriya', 'dhanyavaad', 'alvida', 'madad karo',
    'Hy, tell me about your self!', 'HELLO', 'who are you?',
]

FOOD = [
    'does i have panner pista sweet', 'i want pizza',
    'do you have paneer butter masala', 'hi, sweet chahiye',
    'hello, spicy under 100', 'help me order pizza',
    'tell me about paneer butter masala', 'methai', 'under 100',
    'thanks, order it', 'bye, ek methai bhi bhej do',
]


def test_conversational_matrix():
    for message in CONVERSATIONAL:
        reply = service.conversational_reply(message)
        assert reply and len(reply) < 400, message
        assert service.dish_availability(message) is None, message
    exact = service.conversational_reply('hy tell me about your self')
    assert "I'm Genie" in exact and 'Twiggy' in exact
    assert 'Genie hoon' in service.conversational_reply('tum kaun ho')


def test_food_asks_not_conversational():
    for message in FOOD:
        assert service.conversational_reply(message) is None, message
    # Named-dish flow still works.
    assert service.dish_availability(
        'does i have panner pista sweet')['available'] is False
    assert service.dish_availability(
        'do you have paneer butter masala')['available'] is True


def test_runtime_exact_zero_cards_no_last_ask_poisoning():
    token = service.store.create_user({'name': 'Chat', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'model should not run', 'suggestions': []}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        first = await runtime.chat(token, user['id'], 'METHAI')
        assert first['suggestions']
        for message in ('hy tell me about your self', 'tum kaun ho',
                        'thanks', 'help'):
            out = await runtime.chat(token, user['id'], message)
            assert out['suggestions'] == [], message
            assert 'not on the menu' not in out['reply'], message
        merged = await runtime.chat(token, user['id'], 'UNDER 100')
        assert merged['suggestions']
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in merged['suggestions'])
        assert all(s['price'] <= 100 for s in merged['suggestions'])
        assert calls == []  # deterministic, model never ran

    asyncio.run(scenario())


def test_food_replies_vary_mirror_and_stay_fast():
    token = service.store.create_user({'name': 'Human', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'model should not run', 'suggestions': []}

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        replies = []
        for message in ('METHAI', 'sweet', 'methai', 'sweet'):
            out = await runtime.chat(token, user['id'], message)
            assert out['suggestions']
            assert out['latency_ms'] < 1000, out['latency_ms']
            replies.append(out['reply'])
        assert len(set(replies)) >= 3, replies  # phrasing varies
        # Lone "methai" mirrors Hinglish; plain "sweet" stays English.
        assert 'Samajh gaya' in replies[0] or 'Bilkul' in replies[0] \
            or 'pasand' in replies[0] or 'lijiye' in replies[0]
        spicy = await runtime.chat(token, user['id'], 'teekha under 100')
        assert spicy['suggestions']
        assert all(s['name'].split(' (')[0] not in service.DESSERT_BASES
                   for s in spicy['suggestions'])
        assert calls == []  # template path, no LLM latency

    asyncio.run(scenario())


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_conversational_not_dish_no_last_ask_poisoning():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('const CATALOG_BASES=')
    end = html.index('function renderSuggestionGallery')
    script = """
const state={lastAsk:null,lastSuggestions:[]};
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
for(const m of ['hy tell me about your self','who are you','help',
  'thanks','bye','how are you','tum kaun ho',
  'apne baare mein batao','shukriya','namaste']){
  assert(isConversational(m),'conversational: '+m);
  assert(specificAsk(m)===null,'not dish: '+m);
  assert(!parseAsk(m).query,'no query: '+m);}
let ask=mergeAsk(parseAsk('METHAI'));
assert(ask.query==='sweet','methai');
ask=mergeAsk(parseAsk('hy tell me about your self'));
assert(state.lastAsk.query==='sweet','lastAsk unpoisoned');
state.lastSuggestions=[{name:'Fruit Custard',price:124}];
ask=mergeAsk(parseAsk('UNDER 100'));
assert(ask.query==='sweet'&&ask.budget===100,'merge after chat');
assert(specificAsk('does i have panner pista sweet').available===false,
  'named dish still works');
assert(!isConversational('hi, sweet chahiye'),'mixed food ask');
console.log('ui conversational ok');
""" % html[start:end]
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui conversational ok' in out.stdout


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_food_reply_varies_and_mirrors():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('function isHinglish')
    end = html.index('function answerContextQuestion')
    script = """
const state={};const money=n=>'₹'+n;
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
const replies=[1,2,3,4].map(()=>foodReply('methai',
  {sweet:true,budget:100},4,['sweet','under ₹100']));
assert(new Set(replies).size===4,'variants: '+replies.join(' | '));
assert(replies.every(r=>r.includes('methai')&&r.includes('₹100')),
  'acknowledges ask: '+replies.join(' | '));
const en=foodReply('sweet under 100',{sweet:true,budget:100},4,
  ['sweet','under ₹100']);
assert(!/Samajh|Bilkul|pasand/.test(en),'english stays english: '+en);
console.log('ui food reply ok');
""" % html[start:end]
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui food reply ok' in out.stdout
