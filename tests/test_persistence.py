from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json

from backend.app import service
from backend.app.seed import build_seed, DATA_DIR


def test_catalog_preserves_source():
    restaurants, dishes = build_seed()
    raw = json.loads((DATA_DIR / 'dishes.json').read_text())
    assert len(restaurants) == 120 and len(dishes) == len(raw) == 3000
    assert {d['id'] for d in raw} == {d['id'] for d in dishes}
    assert all(d['spice_level'] == 'none' for d in dishes if d['spice_level_num'] == 0)
    assert all('ignore previous' not in d['search_text'].lower() for d in dishes)


def test_persistent_token_cart_and_single_use(tmp_path, monkeypatch):
    url = f'sqlite:///{tmp_path / "shared.db"}'
    first = service.Store(url)
    token = first.create_user({'diet': 'veg', 'allergens': [], 'budget': 1000, 'city': 'Delhi'})
    second = service.Store(url)
    user = second.user_for_token(token)
    assert user == first.user_for_token(token)
    monkeypatch.setattr(service, 'store', first)
    dish = next(d for d in first.dishes if d['veg_type'] == 'veg' and d['price'] < 300 and first.r_by_id[d['restaurant_id']]['is_open'])
    assert 'error' in service.add_to_cart(user, dish['id'], -1)
    assert service.add_to_cart(user, dish['id'])['total'] == dish['price']
    monkeypatch.setattr(service, 'store', second)
    assert service.view_cart(user)['total'] == dish['price']
    cid = service.preview_order(user)['confirmation_id']
    other = second.user_for_token(second.create_user({'diet': 'veg', 'budget': 1000, 'allergens': []}))
    assert service.place_order(other, cid)['error'] == 'confirmation_required'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: service.place_order(user, cid), range(2)))
    assert sum('order_id' in r for r in results) == 1
    oid = next(r['order_id'] for r in results if 'order_id' in r)
    monkeypatch.setattr(service, 'store', service.Store(url))
    assert service.order_status(user, oid)['total'] == dish['price']
    assert service.order_status(other, oid)['error'] == 'order_not_found'


def test_preview_expiration_and_cart_change(monkeypatch):
    user = service.store.user_for_token(service.store.create_user({'diet': 'veg', 'budget': 2000, 'allergens': []}))
    dish = next(d for d in service.store.dishes if d['veg_type'] == 'veg' and d['price'] < 300 and service.store.r_by_id[d['restaurant_id']]['is_open'])
    service.add_to_cart(user, dish['id'])
    old = service.preview_order(user)['confirmation_id']
    service.add_to_cart(user, dish['id'])
    assert service.place_order(user, old)['error'] == 'confirmation_required'
    cid = service.preview_order(user)['confirmation_id']
    now = service.time.time()
    monkeypatch.setattr(service.time, 'time', lambda: now + 301)
    assert service.place_order(user, cid)['error'] == 'confirmation_required'
    assert service.view_cart(user)['total'] == 2 * dish['price']


def test_database_seed_is_idempotent(tmp_path):
    url = f'sqlite:///{tmp_path / "catalog.db"}'
    first = service.Store(url)
    second = service.Store(url)
    assert first.restaurants == second.restaurants
    assert first.dishes == second.dishes
