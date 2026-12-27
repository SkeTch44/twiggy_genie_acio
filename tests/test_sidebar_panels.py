"""Sidebar panels: My orders / Group order / plate are separate.

Both nav buttons used to open the Your plate drawer, and the plate
drawer still said "Inside your ₹10,00,000 budget" for no-limit users.
"""
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.main import app

client = TestClient(app)
HTML = (Path(__file__).resolve().parents[1] / 'genie-web'
        / 'index.html').read_text()


def _headers():
    token = client.post('/api/eval/token', json={
        'diet': 'nonveg', 'allergens': [], 'city': 'Delhi',
        'budget': 1000000}).json()['token']
    return {'Authorization': f'Bearer {token}'}


def test_orders_list_empty_then_shows_placed_order():
    h = _headers()
    assert client.get('/api/orders', headers=h).json() == {'orders': []}
    from backend.app import service
    user = service.store.user_for_token(h['Authorization'].split()[1])
    rid = service.search_restaurants(user)['restaurants'][0]['id']
    dish_id = next(d['id'] for d in service.get_menu(user, rid)['menu']
                   if d['eligible'])
    client.post(f'/api/cart/add?dish_id={dish_id}', headers=h)
    preview = client.post('/api/orders/preview', headers=h).json()
    placed = client.post(
        '/api/orders/place?confirmation_id=' + preview['confirmation_id'],
        headers=h)
    # UI place needs an address; list must still work either way, so
    # place through the service contract if the UI route refused.
    if placed.status_code != 200 or 'order_id' not in placed.json():
        out = service.place_order(user, preview['confirmation_id'])
        assert 'order_id' in out, out
    orders = client.get('/api/orders', headers=h).json()['orders']
    assert len(orders) == 1
    assert orders[0]['order_id'].startswith('ord_')
    assert orders[0]['items'] and orders[0]['total'] > 0
    assert orders[0]['status'] and orders[0]['placed_at']


def test_each_nav_button_opens_its_own_panel():
    assert "openDrawer('orders')" in HTML and 'id="navOrders"' in HTML
    assert "openDrawer('group')" in HTML and 'id="navGroup"' in HTML
    assert "openDrawer('plate')" in HTML and 'id="cartBtn"' in HTML
    # Plate drawer no longer carries the group section.
    plate = HTML.split('async function renderDrawer()')[1] \
        .split('async function renderOrders()')[0]
    assert 'Order with friends' not in plate
    assert 'Create group link' not in plate
    group = HTML.split('function renderGroupPanel()')[1] \
        .split('/* ---------- preferences')[0]
    assert 'Create group link' in group
    assert 'Your plate' not in group


def test_no_fake_ten_lakh_budget_anywhere_in_ui():
    assert '10,00,000' not in HTML
    assert "state.profile.budget>=1000000?'No budget limit set'" in HTML


def test_plate_clears_after_order_and_completed_badge():
    assert 'state.plateItems=[];state.cart={items:[]' in HTML
    assert "delivered:'✓ Completed'" in HTML
    assert 'data-reorder' in HTML
