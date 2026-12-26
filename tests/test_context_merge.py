"""Context merge: follow-up modifiers inherit the previous ask.

Transcript 26 Dec: "METHAI" showed sweets, then "UNDER 100" showed
generic tasty (vada pav). It must merge: methai + under 100 = sweets
under ₹100 only. Same for spicy, cheaper, south indian, and the other
modifiers (veg only, no dairy, in Chennai, spicy wala). A new category
replaces the old ask.
"""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import langgraph_runtime, service

DESSERTS = {'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
            'Fruit Custard', 'Peanut Chikki'}
SOUTH = {'Masala Dosa', 'Mysore Masala Dosa', 'Idli Sambar', 'Medu Vada',
         'Rava Upma', 'Lemon Rice', 'Chettinad Chicken'}


def _runtime(city='Delhi'):
    token = service.store.create_user({'name': 'Merge', 'city': city})
    user = service.store.user_for_token(token)
    calls = []

    async def stale_turn(*args, **kwargs):
        calls.append(args)
        return {'reply': 'generic tasty', 'suggestions': []}

    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=stale_turn)
    return runtime, token, user, calls


def _bases(out):
    return [s['name'].split(' (')[0] for s in out['suggestions']]


def test_methai_then_under_100_is_sweets_only():
    runtime, token, user, calls = _runtime()

    async def scenario():
        first = await runtime.chat(token, user['id'], 'METHAI')
        assert _bases(first) and set(_bases(first)) <= DESSERTS
        merged = await runtime.chat(token, user['id'], 'UNDER 100')
        assert _bases(merged), merged['reply']
        assert set(_bases(merged)) <= DESSERTS, _bases(merged)
        assert all(s['price'] <= 100 for s in merged['suggestions'])
        assert 'sweet' in merged['reply'] and '100' in merged['reply']
        assert calls == []  # deterministic merge, model never ran

    asyncio.run(scenario())


def test_spicy_then_under_100_no_desserts():
    runtime, token, user, _calls = _runtime()

    async def scenario():
        await runtime.chat(token, user['id'], 'spicy')
        merged = await runtime.chat(token, user['id'], 'under 100')
        assert _bases(merged)
        assert not set(_bases(merged)) & DESSERTS
        assert all(s['price'] <= 100 for s in merged['suggestions'])

    asyncio.run(scenario())


def test_sweet_then_cheaper_is_cheaper_sweets():
    runtime, token, user, _calls = _runtime()

    async def scenario():
        first = await runtime.chat(token, user['id'], 'sweet')
        floor = min(s['price'] for s in first['suggestions'])
        merged = await runtime.chat(token, user['id'], 'cheaper')
        assert _bases(merged)
        assert set(_bases(merged)) <= DESSERTS
        prices = [s['price'] for s in merged['suggestions']]
        assert max(prices) < floor
        assert prices == sorted(prices)

    asyncio.run(scenario())


def test_south_indian_then_under_200():
    runtime, token, user, _calls = _runtime(city='Chennai')

    async def scenario():
        first = await runtime.chat(
            token, user['id'], 'TWIGGY BHAI SOUTH INDIAN HOGA KUCH')
        assert _bases(first) and set(_bases(first)) <= SOUTH
        merged = await runtime.chat(token, user['id'], 'under 200')
        assert _bases(merged)
        assert set(_bases(merged)) <= SOUTH, _bases(merged)
        assert all(s['price'] <= 200 for s in merged['suggestions'])

    asyncio.run(scenario())


def test_other_modifiers_merge_and_new_category_replaces():
    runtime, token, user, _calls = _runtime()

    async def scenario():
        await runtime.chat(token, user['id'], 'methai')
        no_dairy = await runtime.chat(token, user['id'], 'no dairy')
        assert _bases(no_dairy) == ['Peanut Chikki']
        # New category replaces: spicy under 100 after sweets is spicy,
        # not a merged sweet search.
        spicy = await runtime.chat(token, user['id'], 'spicy under 100')
        assert _bases(spicy)
        assert not set(_bases(spicy)) & DESSERTS
        # City modifier merges into the last ask.
        south = await runtime.chat(token, user['id'], 'south indian')
        assert south['suggestions'] == []  # Delhi dataset has none
        # Different city than taste asks first; No keeps taste and
        # merges the city modifier into the last ask for this chat.
        conflict = await runtime.chat(token, user['id'], 'in Chennai')
        assert conflict['city_conflict']['to'] == 'Chennai'
        chennai = await runtime.chat(token, user['id'], 'no')
        assert _bases(chennai) and set(_bases(chennai)) <= SOUTH
        assert service.store.user_for_token(token)['city'] == 'Delhi'

    asyncio.run(scenario())


def test_modifier_detection_units():
    m = langgraph_runtime._modifier_only
    assert m('under 100')['budget'] == 100
    assert m('100 ke andar')['budget'] == 100
    assert m('cheaper')['cheaper']
    assert m('veg only')['restriction']
    assert m('no dairy')['restriction']
    assert m('in Chennai')['city'] == 'Chennai'
    assert m('spicy wala')['spicy_wala']
    assert m('spicy under 100') is None  # new category, stands alone
    assert m('methai under 100') is None
    assert m('cheaper sweets') is None
    assert m('hello') is None


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_merge_ask_inherits_previous_category():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('const CATALOG_BASES=')
    end = html.index('function renderSuggestionGallery')
    script = """
const state={lastAsk:null,lastSuggestions:[]};
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
let ask=mergeAsk(parseAsk('METHAI'));
assert(ask.query==='sweet'&&ask.sweet,'methai sweet');
state.lastSuggestions=[{name:'Fruit Custard',price:124}];
ask=mergeAsk(parseAsk('UNDER 100'));
assert(ask.query==='sweet'&&ask.sweet&&ask.budget===100,
  'methai+under100 merged: '+JSON.stringify(ask));
ask=mergeAsk(parseAsk('spicy'));
assert(ask.query==='spicy'&&!ask.sweet,'new category replaces');
ask=mergeAsk(parseAsk('under 100'));
assert(ask.query==='spicy'&&ask.budget===100,'spicy+under100');
ask=mergeAsk(parseAsk('sweet'));
state.lastSuggestions=[{name:'Fruit Custard',price:124},
  {name:'Gulab Jamun',price:151}];
ask=mergeAsk(parseAsk('cheaper'));
assert(ask.query==='sweet'&&ask.budget===123&&ask.cheaper,'cheaper sweet');
ask=mergeAsk(parseAsk('south indian'));
assert(ask.category==='south indian','south indian category');
ask=mergeAsk(parseAsk('under 200'));
assert(ask.category==='south indian'&&ask.budget===200,
  'south indian+under200');
ask=mergeAsk(parseAsk('in Chennai'));
assert(ask.category==='south indian'&&ask.city==='Chennai','city merge');
ask=mergeAsk(parseAsk('spicy under 100'));
assert(ask.query==='spicy'&&!ask.category,'spicy under 100 replaces');
console.log('ui merge ok');
""" % html[start:end]
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui merge ok' in out.stdout
