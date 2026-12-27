"""Transcript bugs: group hijack, stale cart, typo address.

Sweet cards -> brownie/rasmalai taps landed on a group plate the user
never started, "order my above" reviewed a stale Schezwan cart, and a
typo'd address in chat was ignored.
"""
import asyncio
import uuid
from pathlib import Path

from backend.app import address_chat, langgraph_runtime, service

PROFILE = {'name': 'Rohan Kumar', 'diet': 'nonveg', 'allergens': [],
           'city': 'Delhi', 'budget': 2000}
TYPO = ('my number is 9812345678 , adrss 22/413caali viaalh4 , '
        'landmark  tailors')
HTML = (Path(__file__).resolve().parents[1] / 'genie-web'
        / 'index.html').read_text()


def _user():
    token = service.store.create_user(dict(PROFILE))
    return token, service.store.user_for_token(token)


def test_typo_address_extracted_for_review():
    out = address_chat.parse_address(TYPO, PROFILE)
    assert out['missing'] == []
    assert out['phone'] == '9812345678'
    assert out['address_line'] == '22/413caali viaalh4'
    assert out['landmark'] == 'tailors'
    assert out['city'] == 'Delhi'
    assert out['recipient_name'] == 'Rohan Kumar'


def test_typo_address_asks_only_missing_name_city():
    out = address_chat.parse_address(TYPO, {})
    assert out['phone'] == '9812345678'
    assert out['landmark'] == 'tailors'
    assert out['missing'] == ['recipient_name', 'city']


def test_typo_address_chat_returns_review_card():
    token, user = _user()

    async def never(*args, **kwargs):
        raise AssertionError('model must not run for address turns')

    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=never)
    out = asyncio.run(runtime.chat(token, user['id'], TYPO))
    review = out['address_review']
    assert review['confirmed'] is False
    assert review['address']['phone'] == '9812345678'
    assert review['address']['landmark'] == 'tailors'
    assert 'Review' in out['reply'] or 'review' in out['reply']


def _dish_at(user, restaurant_id, base):
    menu = service.get_menu(user, restaurant_id)['menu']
    return next(d for d in menu
                if d['name'].split(' (')[0] == base and d['eligible'])


def test_plate_rebuild_replaces_stale_cart_exact_sequence():
    """Stale Schezwan in backend cart; selected brownie+rasmalai from
    one place must be the whole review (the UI syncPlateToCart flow)."""
    _token, user = _user()
    # Find one Delhi place serving both sweets, another serving Schezwan.
    sweet_place = schezwan = None
    for r in service.search_restaurants(
            user, 'sweet', city='Delhi', limit=30)['restaurants']:
        names = {d['name'].split(' (')[0]
                 for d in service.get_menu(user, r['id'])['menu']
                 if d['eligible']}
        if {'Chocolate Brownie', 'Rasmalai'} <= names:
            sweet_place = r['id']
            break
    for r in service.search_restaurants(
            user, 'Schezwan Fried Rice', city='Delhi',
            limit=30)['restaurants']:
        if r['id'] != sweet_place:
            schezwan = _dish_at(user, r['id'], 'Schezwan Fried Rice')
            break
    assert sweet_place and schezwan
    brownie = _dish_at(user, sweet_place, 'Chocolate Brownie')
    rasmalai = _dish_at(user, sweet_place, 'Rasmalai')
    # Stale cart from an old chat.
    service.add_to_cart(user, schezwan['id'])
    assert service.view_cart(user)['items'][0]['name'].startswith(
        'Schezwan')
    # syncPlateToCart: clear, then add exactly the selected items.
    for item in service.view_cart(user)['items']:
        service.add_to_cart(user, item['dish_id'], operation='remove')
    service.add_to_cart(user, brownie['id'])
    cart = service.add_to_cart(user, rasmalai['id'])
    assert [i['name'].split(' (')[0] for i in cart['items']] == [
        'Chocolate Brownie', 'Rasmalai']
    assert cart['total'] == brownie['price'] + rasmalai['price']
    preview = service.preview_order(user)
    assert preview['total'] == cart['total']
    assert all('Schezwan' not in i['name'] for i in preview['items'])


def test_group_multi_restaurant_message_explains_choice():
    _t, host = _user()
    group = service.create_group(host)
    places = service.search_restaurants(
        host, 'tasty', city='Delhi', limit=10)['restaurants']
    first = next(d for d in service.get_menu(
        host, places[0]['id'])['menu'] if d['eligible'])
    other_place = next(r for r in places if r['id'] != places[0]['id'])
    other = next(d for d in service.get_menu(
        host, other_place['id'])['menu'] if d['eligible'])
    assert 'error' not in service.add_to_group(
        host, group['code'], first['id'])
    refused = service.add_to_group(host, group['code'], other['id'])
    assert refused['error'] == 'one_restaurant_per_cart'
    assert other_place['name'] in refused['message']
    assert places[0]['name'] in refused['message']
    assert 'separate' in refused['message']
    assert 'Group is ordering from another restaurant' not in \
        refused['message']


def test_ui_group_explicit_and_plate_single_source():
    # Group only after explicit create/join; never from a stale URL alone.
    assert "group:null,pendingGroup:new URLSearchParams" in HTML
    assert 'Group order started in this chat' in HTML
    assert 'You joined a group order in this chat' in HTML
    assert 'Leave group — order for myself' in HTML
    assert "state.group?'Add to group':'Order it'" in HTML
    # No leak across chats/orders.
    assert 'state.plateItems=[];clearGroup();' in HTML
    # "Order my above" reviews this chat's plate; sync rebuilds cart.
    assert 'order my above' in HTML
    assert 'async function syncPlateToCart()' in HTML
    assert 'Your plate:' in HTML
    # Typo address recognised in the UI router too.
    assert 'adrss' in HTML and 'my number is' in HTML


def test_ui_chat_title_is_first_query_small_heading():
    assert 'function chatTitleFrom(text)' in HTML
    assert "find(m=>m.role==='user'" in HTML
    assert 't.length>42' in HTML
    # Big date heading gone, and no in-chat title label at all (Rohan,
    # 27 Dec): titles live in the drawer history list, delete X stays.
    assert 'clamp(30px,4vw,44px)' not in HTML
    assert 'threadTitle' not in HTML
    assert 'data-delchat' in HTML
