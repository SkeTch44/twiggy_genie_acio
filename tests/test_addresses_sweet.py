"""Delivery addresses (self/other) + sweet-category regression tests.

User feedback: budget slider removed, address before ordering, and
"sweet" must never return Pani Puri.
"""
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import service
from backend.app.main import app
from backend.app.mcp_contract import validate_output

client = TestClient(app)
DESSERTS = {'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
            'Fruit Custard', 'Peanut Chikki'}
ADDRESS = {'recipient_type': 'other', 'recipient_name': 'Mansi',
           'phone': '9876543210', 'address_line': '22/413 Sarita Vihar',
           'landmark': 'Near metro station', 'city': 'Delhi'}


def user(**changes):
    profile = dict(diet='veg', allergens=['peanut'], city='Delhi',
                   budget=1000)
    return service.store.user_for_token(
        service.store.create_user({**profile, **changes}))


def _dish_names(result):
    return [d['name'] for r in result['restaurants']
            for d in r['recommended_dishes']]


def test_sweet_under_100_returns_only_desserts():
    u = user()
    for query in ('sweet under 100', 'meetha khana hai 100 ke andar',
                  'dessert', 'kuch meetha'):
        result = service.search_restaurants(u, query=query, max_price=100,
                                            limit=30)
        assert validate_output('search_restaurants', result) == result
        names = _dish_names(result)
        assert names, query
        assert all(n.split(' (')[0] in DESSERTS for n in names), (query, names)
        assert not any('Pani Puri' in n for n in names)
        # Peanut allergy: chikki can never surface.
        assert not any('Peanut Chikki' in n for n in names)


def test_sweet_no_fit_names_nearest_dessert_not_chaat():
    u = user()
    result = service.search_restaurants(u, query='sweet', max_price=50,
                                        limit=30)
    assert validate_output('search_restaurants', result) == result
    assert result['restaurants'] == []
    nearest = result['nearest_dessert']
    assert nearest['name'].split(' (')[0] in DESSERTS
    assert nearest['price'] > 50


def test_address_crud_isolation_and_validation():
    u, other = user(), user()
    saved = service.store.create_address(u, ADDRESS)
    assert saved['recipient_type'] == 'other'
    assert [a['id'] for a in service.store.list_addresses(u)] == [saved['id']]
    assert service.store.list_addresses(other) == []
    assert service.store.address_for(other, saved['id']) is None
    bad = service.store.create_address(u, {**ADDRESS, 'phone': '123'})
    assert bad['error'] == 'invalid_address'


def test_ui_place_requires_saved_address_and_snapshots_it():
    u = user()
    dish = next(d for d in service.store.dishes
                if d['name'].startswith('Pav Bhaji')
                and service.store.r_by_id[d['restaurant_id']]['city'] == 'Delhi'
                and service.store.r_by_id[d['restaurant_id']]['is_open'])
    assert 'error' not in service.add_to_cart(u, dish['id'])
    cid = service.preview_order(u)['confirmation_id']
    refused = service.place_order(u, cid, require_address=True)
    assert refused['error'] == 'address_required'
    # Confirmation survives the refused attempt; add address, review-
    # confirm it (human-in-the-loop), then place.
    saved = service.store.create_address(u, ADDRESS)
    unreviewed = service.place_order(u, cid, address_id=saved['id'],
                                     require_address=True)
    assert unreviewed['error'] == 'address_confirmation_required'
    service.store.confirm_address(u, saved['id'])
    placed = service.place_order(u, cid, address_id=saved['id'],
                                 require_address=True)
    assert placed['delivery_address']['recipient_name'] == 'Mansi'
    latest = service.latest_order(u)['order']
    assert latest['delivery_address']['address_line'] == ADDRESS['address_line']
    status = service.order_status(u, placed['order_id'])
    assert status['delivery_address']['city'] == 'Delhi'
    assert validate_output('order_status', status) == status


def test_address_api_requires_auth_and_round_trips():
    token = client.post('/api/eval/token', json={
        'diet': 'veg', 'allergens': [], 'city': 'Delhi',
        'budget': 500}).json()['token']
    headers = {'Authorization': f'Bearer {token}'}
    assert client.get('/api/addresses').status_code == 401
    created = client.post('/api/addresses', json=ADDRESS, headers=headers)
    assert created.status_code == 201
    listed = client.get('/api/addresses', headers=headers).json()
    assert listed['addresses'][0]['recipient_name'] == 'Mansi'


def test_budget_widget_removed_from_ui():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'Play with your budget' not in html
    assert 'budgetWidget' not in html
    assert 'Where should we deliver?' in html
