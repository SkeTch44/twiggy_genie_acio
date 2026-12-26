"""Greeting prefix + location follow-up + who variants transcript.

"hy dosha milega" named a dish "Hy dosa" with a 1239 km card;
"ye kha h" clarified instead of answering from the shown cards;
"tell who are you" clarified instead of introducing Genie.
Root classes: greeting prefixes are never content, location
follow-ups resolve from last cards, cross-city distance is a city
label, never four-digit km/min.
"""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app import langgraph_runtime, service

WHO = ['tell who are you', 'tell me who are you',
       'tell me who are you, tum kon ho', 'who r you',
       'tum kon ho', 'aap kon ho', 'kon ho tum',
       'hy who are you', 'hello tum kaun ho']
GREETING_FOOD = ['hy dosha milega', 'hi dosa milega',
                 'hello, sweet chahiye', 'hey spicy under 100',
                 'namaste methai hai?', 'genie dosa khane ka mn h']
LOCATION = ['ye kha h', 'yeh kahan hai', 'ye restaurant kahan hai',
            'me resturant kha h', 'restaurant kahan hai',
            'where is this restaurant', 'where is it']


def test_who_variants_intro_zero_dish():
    for message in WHO:
        reply = service.conversational_reply(message)
        assert reply and 'Genie' in reply, message
        assert service.dish_availability(message) is None, message
        assert service.classify_intent(message)['intent'] == \
            'conversational', message


def test_greeting_prefix_never_dish_content():
    for message in GREETING_FOOD:
        assert service.conversational_reply(message) is None, message
    named = service.dish_availability('hy dosha milega')
    assert named['available'] is True and named['query'] == 'dosa'
    assert named['requested'] == 'Dosa'  # never "Hy dosa"
    assert service.dish_availability(
        'genie dosa khane ka mn h')['query'] == 'dosa'


def test_location_followup_class():
    for message in LOCATION:
        assert service.location_followup(message), message
        route = service.classify_intent(message)
        assert route['kind'] == 'restaurant_location', message
        assert service.dish_availability(message) is None, message
    assert not service.location_followup('dosa kahan milega')
    assert not service.location_followup('sweet under 100')


def test_cross_city_distance_sane():
    # Delhi coords against a Hyderabad restaurant: origin falls back
    # to the restaurant city centre, never 1239 km / 3415 min.
    user = {'city': 'Delhi', 'diet': 'nonveg', 'allergens': []}
    result = service.search_restaurants(
        user, 'dosa', city='Hyderabad', lat=28.5355, lng=77.2870)
    assert result['restaurants']
    for rest in result['restaurants']:
        assert rest['city'] == 'Hyderabad'
        assert rest['distance_km'] <= 60, rest
        assert rest['eta_min'] <= 180, rest


def test_exact_transcript_flow():
    token = service.store.create_user({'name': 'Rohan', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    calls = []

    async def model_turn(*args, **kwargs):
        calls.append(args)
        raise AssertionError('deterministic path must not call the LLM')

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        delhi = (28.5355, 77.2870)
        # Delhi has no dosa: honest, zero cards, no "Hy dosa".
        out = await runtime.chat(token, user['id'], 'hy dosha milega',
                                 location=delhi)
        assert 'Hy dosa' not in out['reply']
        assert 'not available in Delhi' in out['reply']
        assert out['suggestions'] == []
        # Switch city, same ask with Delhi coords: Hyderabad cards,
        # sane distance, city labelled.
        await runtime.chat(token, user['id'],
                           'change my taste to hyderabad city')
        out = await runtime.chat(token, user['id'], 'hy dosha milega',
                                 location=delhi)
        assert out['suggestions'], out['reply']
        assert all('dosa' in s['name'].casefold()
                   for s in out['suggestions'])
        assert all(s['city'] == 'Hyderabad' for s in out['suggestions'])
        assert all(s['distance_km'] <= 60 for s in out['suggestions'])
        assert '1239' not in out['reply']
        # Location follow-ups answer from the shown cards.
        for message in ('ye kha h', 'me resturant kha h'):
            out = await runtime.chat(token, user['id'], message,
                                     location=delhi)
            assert 'Hyderabad' in out['reply'], out['reply']
            assert '1239' not in out['reply']
            assert '3415' not in out['reply']
            assert 'Samajh nahi' not in out['reply']
            assert out['suggestions'] == []
        # Who variants: intro, zero cards.
        for message in ('tell who are you',
                        'tell me who are you, tum kon ho'):
            out = await runtime.chat(token, user['id'], message)
            assert 'Genie' in out['reply'], out['reply']
            assert out['suggestions'] == []
            assert 'what are you craving' not in out['reply']
        assert calls == []

    asyncio.run(scenario())


@pytest.mark.skipif(not shutil.which('node'), reason='node not available')
def test_ui_mirror_greeting_location_who():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    start = html.index('function distanceText')
    end = html.index('/* ---------- banners ---------- */')
    cat_start = html.index('const CATALOG_BASES=')
    cat_end = html.index('function renderSuggestionGallery')
    ctx_start = html.index('function isHinglish')
    ctx_end = html.index('async function answerOrderQuestion')
    script = """
const state={lastAsk:null,lastSuggestions:[],profile:{city:'Delhi'},
 blockedSweets:[]};
const money=n=>'₹'+n;const msgs=[];
function addMsg(cls,text){msgs.push(text)}
%s
%s
%s
const assert=(c,m)=>{if(!c)throw new Error(m)};
for(const m of %s){assert(isConversational(m),'who: '+m);
 assert(specificAsk(m)===null,'not dish: '+m);
 assert(classifyIntent(m)==='conversational','route: '+m);}
const named=specificAsk('hy dosha milega');
assert(named.available&&named.query==='dosa'&&named.requested==='Dosa',
 'hy dosha: '+JSON.stringify(named));
assert(!isConversational('hy dosha milega'),'greeting food stays food');
assert(distanceText({city:'Hyderabad',distance_km:1239.2,eta_min:3415})
 ==='Hyderabad','cross-city label');
assert(distanceText({city:'Delhi',distance_km:4.24,eta_min:32})
 .includes('4.2 km'),'same-city distance');
state.lastSuggestions=[{name:'Mysore Masala Dosa (Regular)',
 restaurant_name:'Tiffin Hub 10',city:'Hyderabad',
 distance_km:1239.2,eta_min:3415}];
assert(answerContextQuestion('ye kha h'),'ye kha h handled');
assert(msgs.at(-1).includes('Hyderabad')
 &&!msgs.at(-1).includes('1239'),'location answer: '+msgs.at(-1));
assert(answerContextQuestion('me resturant kha h'),'resturant handled');
assert(classifyIntent('ye kha h')==='general','location route');
console.log('ui greeting location ok');
""" % (html[start:end], html[cat_start:cat_end],
       html[ctx_start:ctx_end],
       str(WHO).replace("'", '"'))
    out = subprocess.run(['node', '-e', script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert 'ui greeting location ok' in out.stdout


def test_address_prefix_and_invalid_phone():
    from backend.app import address_chat
    bad = address_chat.parse_address(
        'mera new address hai 22/413 Aali village Sarita Vihar '
        'Delhi 110076, phone 85254599656',
        {'name': 'Rohan', 'city': 'Delhi'})
    assert bad['invalid_phone'] == '85254599656'
    assert bad['missing'] == ['phone']
    assert 'new address' not in bad['address_line'].casefold()
    good = address_chat.parse_address(
        'mera naya address hai 22/413 Aali village Sarita Vihar '
        'Delhi 110076, phone 8527520975',
        {'name': 'Rohan', 'city': 'Delhi'})
    assert good['missing'] == [] and good['phone'] == '8527520975'
    assert 'address' not in good['address_line'].casefold()


def test_next_step_after_address_confirm_and_invalid_phone_reply():
    token = service.store.create_user({'name': 'Rohan', 'city': 'Delhi'})
    user = service.store.user_for_token(token)

    async def model_turn(*args, **kwargs):
        raise AssertionError('deterministic path must not call the LLM')

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        out = await runtime.chat(
            token, user['id'],
            'mera new address hai 22/413 Aali village Sarita Vihar '
            'Delhi 110076, phone 85254599656')
        assert '85254599656' in out['reply']
        assert '11 digit' in out['reply']
        assert out['step'] == 'address_review'
        out = await runtime.chat(token, user['id'], '8527520975')
        assert out['address_review']['address']['phone'] == '8527520975'
        out = await runtime.chat(token, user['id'], 'shi hai next step')
        assert out['address_review']['confirmed'] is True
        assert out['step'] == 'payment_pending'
        out = await runtime.chat(token, user['id'], 'shi hai next step')
        assert 'payment' in out['reply'].casefold()
        assert 'craving' not in out['reply'].casefold()
        assert 'Samajh nahi' not in out['reply']
        assert out['step'] == 'payment_pending'

    asyncio.run(scenario())


def test_preview_cross_city_fields():
    token = service.store.create_user({'name': 'Rohan', 'city': 'Delhi'})
    user = service.store.user_for_token(token)
    result = service.search_restaurants(
        user, 'dosa', city='Hyderabad', lat=28.5355, lng=77.2870)
    dish = result['restaurants'][0]['recommended_dishes'][0]
    service.add_to_cart(user, dish['id'], 1)
    preview = service.preview_order(user)
    assert preview['restaurant_city'] == 'Hyderabad'
    assert preview['distance_km'] <= 60
    assert preview['eta_min'] <= 180
