"""Transcript: sweetsz, ?, 100 ki methai+kro, friend Pune, Jenny
pao bhaji, address phone/landmark parsing."""
import asyncio
import itertools
from pathlib import Path

from backend.app import address_chat, auth, langgraph_runtime, service
from backend.app.profiles import Profile


def test_spelling_budget_category_matrix():
    for sweet in ('sweetsz', 'sweetz', 'sweets', 'methai', 'mithai'):
        for budget_phrase in ('100 rs', 'rs 100', '100 rupees',
                              '100 ki', 'under 100'):
            msg = f'suggest me {budget_phrase} {sweet}'
            assert service.category_of(msg) == 'sweet', msg
            assert service.budget_from_message(msg) == 100, msg
            assert service.dish_availability(msg) is None, msg
            assert service.classify_intent(msg)['kind'] == 'category'


def test_punctuation_and_friend_and_jenny():
    for msg in ('?', '??', '...', '?!'):
        route = service.classify_intent(msg)
        assert route['intent'] == 'unclear'
        assert route['kind'] == 'punctuation'
    for msg in ('i want to order for my frind she lives in the pune.',
                'order for my friend, she lives in Pune',
                'meri dost ke liye order karna hai, Pune me rehti hai'):
        assert service.dish_availability(msg) is None, msg
        route = service.classify_intent(msg)
        assert route['kind'] == 'friend_order', (msg, route)
    for greet in ('Hey Jenny', 'Hi Genie', 'Hello', 'Hey'):
        named = service.dish_availability(
            f'{greet}, can you order me pao bhaji?')
        assert named['available'] and named['canonical'] == 'Pav Bhaji'


def test_address_parse_matrix():
    profile = {'name': 'BIRENDERA NIMMI KUMAR', 'city': 'Pune'}
    draft = address_chat.parse_address(
        'My address is 22413, Aliyo Village, Pune. Code is 110076 '
        'and my number is 852752075 and landmark is Rohan Taylor.',
        profile)
    assert draft['invalid_phone'] == '852752075'  # 9 digits, flagged
    assert draft['missing'] == ['phone']
    assert draft['landmark'] == 'Rohan Taylor'
    assert '22413' in draft['address_line']
    assert 'Aliyo Village' in draft['address_line']
    assert '110076' in draft['address_line']
    for junk in ('Code is', 'my number is', '852752075', 'landmark',
                 'and and'):
        assert junk not in draft['address_line'], draft
    for phone in ('8527-520975', '85275 20975', '8527520975',
                  '+91 85275-20975'):
        done = address_chat.parse_address(
            f"It's {phone}. Delivable person will be call on this "
            'number.', profile, draft)
        assert done['phone'] == '8527520975', (phone, done)
        assert done['missing'] == []


def test_exact_flow():
    token = auth.signup(
        service.store, 'transcript-tester@example.com',
        'test-password-123',
        Profile(name='BIRENDERA NIMMI KUMAR').model_dump())
    user = service.store.user_for_token(token)

    async def model_turn(*args, **kwargs):
        raise AssertionError('deterministic path must not call LLM')

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        await runtime.chat(token, user['id'],
                           'change my taste to hyderabad city')
        # 100 ki methai: Hyderabad has no sweets, switch offer.
        out = await runtime.chat(token, user['id'], '100 ki methai')
        assert out['suggestions'] == [], out['reply']
        assert 'not on the menu' not in out['reply']
        assert 'kro' in out['reply'], out['reply']
        # "?" clarifies in context, never searches.
        out = await runtime.chat(token, user['id'], '?')
        assert out['suggestions'] == []
        assert 'Nothing matched' not in out['reply']
        # kro confirms switch + continues original request.
        out = await runtime.chat(token, user['id'], 'kro')
        assert out['suggestions'], out['reply']
        assert all(s['price'] <= 100 for s in out['suggestions'])
        assert all(s['name'].split(' (')[0] in service.DESSERT_BASES
                   for s in out['suggestions'])
        assert 'at ₹100' in out['reply'], out['reply']
        # suggest sweetsz spelling + budget.
        out = await runtime.chat(
            token, user['id'], 'suggest me 100 rs sweetsz')
        assert out['suggestions'], out['reply']
        assert all(s['price'] <= 100 for s in out['suggestions'])
        # Friend in Pune: her city is used for this order directly,
        # no taste-city conflict (friend's city != my taste city;
        # Rohan screenshot 27 Dec: Bangalore friend answered Delhi).
        await runtime.chat(token, user['id'],
                           'change my taste to hyderabad city')
        out = await runtime.chat(
            token, user['id'],
            'i want to order for my frind she lives in the pune.')
        assert not out.get('city_conflict'), out['reply']
        assert out['suggestions'] == []
        assert 'friend' in out['reply'].casefold()
        assert 'Pune' in out['reply']
        assert 'not on the menu' not in out['reply']
        assert service.store.user_for_token(token)['city'] == \
            'Hyderabad'
        # Jenny pao bhaji.
        out = await runtime.chat(
            token, user['id'], 'Hey Jenny, can you order me pao bhaji?')
        assert out['suggestions'], out['reply']
        assert all('Pav Bhaji' in s['name']
                   for s in out['suggestions'])
        # Address: invalid 9-digit flagged, no garbage name, then
        # formatted phone completes the draft.
        out = await runtime.chat(
            token, user['id'],
            'My address is 22413, Aliyo Village, Pune. Code is '
            '110076 and my number is 852752075 and landmark is '
            'Rohan Taylor.')
        assert '852752075' in out['reply'] and '9 digit' in out['reply']
        assert 'BIRENDERA' not in out['reply'], out['reply']
        out = await runtime.chat(
            token, user['id'],
            "It's 8527-520975. Delivable person will be call on "
            'this number.')
        review = out.get('address_review') or {}
        assert review.get('address'), out['reply']
        assert review['address']['phone'] == '8527520975'
        assert review['address']['landmark'] == 'Rohan Taylor'

    asyncio.run(scenario())


def test_ui_mirror_strings():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    for needle in ('sweetsz', 'pao', 'jenny', 'kro|karo',
                   'pendingCityAsk={text,ask:{...ask,city:',
                   'she lives'):
        assert needle in html, needle


def test_name_never_invented():
    # No given name + no account name: ask, never invent one.
    draft = address_chat.parse_address(
        'My address is 22413, Aliyo Village, Pune 110076, '
        'phone 8527520975', {'name': '', 'city': 'Pune'})
    assert draft['recipient_name'] == ''
    assert 'recipient_name' in draft['missing']
    # Account name is used as-is (title-cased), not replaced.
    draft = address_chat.parse_address(
        'My address is 22413, Aliyo Village, Pune 110076, '
        'phone 8527520975',
        {'name': 'BIRENDERA NIMMI KUMAR', 'city': 'Pune'})
    assert draft['recipient_name'] == 'Birendera Nimmi Kumar'
    # Given recipient name wins over account name.
    draft = address_chat.parse_address(
        'deliver to Aman, 22413 Aliyo Village Pune 110076, '
        'phone 8527520975',
        {'name': 'Rohan Kumar', 'city': 'Pune'})
    assert draft['recipient_name'] == 'Aman'


def test_same_restaurant_suggestions():
    user = {'id': 'menu-tester', 'diet': 'nonveg', 'allergens': [],
            'budget': 100000, 'city': 'Pune'}
    dish = next(d for d in service.store.dishes
                if service.store.r_by_id[d['restaurant_id']]['city']
                == 'Pune')
    out = service.get_menu(user, dish['restaurant_id'])
    assert out['menu']
    assert all(d['restaurant_id'] == dish['restaurant_id']
               for d in out['menu'])
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'showSameRestaurant' in html
    assert 'add to the same plate' in html
    assert 'restaurant_id:r.id' in html
