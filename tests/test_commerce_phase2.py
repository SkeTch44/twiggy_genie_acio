from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app import db, service
from backend.app.main import app

client = TestClient(app)


def user(**overrides):
    profile = dict(diet='veg', allergens=[], city='Delhi', budget=5000)
    return service.store.user_for_token(service.store.create_user({**profile, **overrides}))


def dishes_for(u):
    for r in service.store.restaurants:
        if r['city'] == u['city'] and r['is_open']:
            ds = [d for d in service.store.dishes if d['restaurant_id'] == r['id'] and d['veg_type'] == 'veg']
            if len(ds) >= 2:
                return ds[:2]
    raise AssertionError('fixture unavailable')


def test_signup_login_and_token_rotation():
    email = f'{uuid4().hex}@example.com'
    body = {'email': email, 'password': 'example-password-123', 'profile': {'diet': 'veg', 'allergens': ['Peanuts'], 'city': 'delhi', 'budget': 500}}
    result = client.post('/api/auth/signup', json=body)
    assert result.status_code == 201
    old = result.json()['token']
    headers = {'Authorization': f'Bearer {old}'}
    assert client.get('/api/profile', headers=headers).json()['allergens'] == ['peanut']
    assert client.post('/api/auth/signup', json=body).status_code == 409
    assert client.post('/api/auth/login', json={'email': email, 'password': 'wrong'}).status_code == 401
    new = client.post('/api/auth/login', json={'email': email.upper(), 'password': body['password']}).json()['token']
    assert new != old
    assert client.get('/api/profile', headers=headers).status_code == 401
    assert client.get('/api/profile', headers={'Authorization': f'Bearer {new}'}).status_code == 200
    with service.store.engine.connect() as conn:
        account = conn.execute(select(db.accounts).where(db.accounts.c.email == email)).mappings().one()
        assert account['password_hash'].startswith('$argon2id$')
        token_hash = conn.execute(select(db.users.c.token_hash).where(db.users.c.id == account['user_id'])).scalar_one()
        assert new not in token_hash


def test_atomic_cart_edits_and_preview_invalidation():
    u = user()
    a, b = dishes_for(u)
    assert service.add_to_cart(u, a['id'])['total'] == a['price']
    first = service.preview_order(u)['confirmation_id']
    assert service.add_to_cart(u, a['id'], 2, 'set_quantity')['total'] == 2*a['price']
    assert service.place_order(u, first)['error'] == 'confirmation_required'
    assert service.add_to_cart(u, b['id'], 1, 'replace', a['id'])['total'] == b['price']
    assert service.add_to_cart(u, b['id'], 1, 'remove')['items'] == []
    assert service.view_cart(u)['restaurant_id'] is None


def test_failed_replacement_preserves_cart_and_preview():
    u = user()
    a, _ = dishes_for(u)
    bad = next(d for d in service.store.dishes if d['restaurant_id'] == a['restaurant_id'] and d['veg_type'] != 'veg')
    original = service.add_to_cart(u, a['id'])
    cid = service.preview_order(u)['confirmation_id']
    assert service.add_to_cart(u, bad['id'], 1, 'replace', a['id'])['error'] == 'guardrail_blocked'
    assert service.view_cart(u) == original
    assert 'order_id' in service.place_order(u, cid)


def test_one_restaurant_and_qty_limits():
    u = user(budget=1_000_000)
    a,b = dishes_for(u)
    other = next(d for d in service.store.dishes if d['restaurant_id'] != a['restaurant_id'] and d['veg_type'] == 'veg' and service.store.r_by_id[d['restaurant_id']]['is_open'])
    service.add_to_cart(u, a['id'], 10)
    assert service.add_to_cart(u, a['id'], 1)['error'] == 'quantity_limit'
    assert service.add_to_cart(u, other['id'])['error'] == 'one_restaurant_per_cart'
    assert service.add_to_cart(u, b['id'], 10)['total'] == 10*(a['price']+b['price'])
    assert service.add_to_cart(u, b['id'], True)['error'] == 'quantity_limit'


def test_search_combines_filters_on_same_dish():
    u = user(diet='jain', allergens=['peanut'], budget=300)
    results = service.search_restaurants(u, max_price=250, min_rating=4, max_eta_min=30, limit=120)['restaurants']
    for r in results:
        assert r['city'] == 'Delhi' and r['is_open'] and r['rating'] >= 4
        menu = service.get_menu(u, r['id'])['menu']
        eligible = [d for d in menu if d['eligible'] and d['price'] <= 250 and d['eta_min'] <= 30]
        assert eligible and len(eligible) == r['eligible_dish_count']
    assert results, 'search test must not pass vacuously'
    assert service.search_restaurants(u, max_price=0)['restaurants'] == []
    assert service.search_restaurants(u, max_eta_min=0)['restaurants'] == []


def test_eta_at_restaurant_coordinates():
    u = user()
    d, _ = dishes_for(u)
    r = service.store.r_by_id[d['restaurant_id']]
    near = user(lat=r['lat'], lng=r['lng'])
    result = service.get_menu(near, r['id'])
    match = next(x for x in result['menu'] if x['id'] == d['id'])
    # At the restaurant: prep + 5-minute handover buffer, no ride time.
    assert match['distance_km'] == 0
    assert match['eta_min'] == d['prep_minutes'] + service.DELIVERY_BUFFER_MIN


def test_live_catalog_closure_rechecked_at_placement():
    u = user()
    a,_ = dishes_for(u)
    service.add_to_cart(u,a['id'])
    cid = service.preview_order(u)['confirmation_id']
    rid = a['restaurant_id']
    try:
        with service.store.engine.begin() as c:
            c.execute(db.restaurants.update().where(db.restaurants.c.id == rid).values(is_open=False))
        assert service.place_order(u,cid)['error'] == 'guardrail_blocked'
        assert not any(r['id'] == rid for r in service.search_restaurants(u, limit=120)['restaurants'])
        assert service.add_to_cart(u,a['id'])['error'] == 'guardrail_blocked'
        assert service.store.orders_for(u) == []
    finally:
        with service.store.engine.begin() as c:
            c.execute(db.restaurants.update().where(db.restaurants.c.id == rid).values(is_open=True))


def test_same_total_changed_line_prices_invalidates_preview():
    u = user()
    a,b = dishes_for(u)
    service.add_to_cart(u,a['id'])
    service.add_to_cart(u,b['id'])
    cid = service.preview_order(u)['confirmation_id']
    try:
        with service.store.engine.begin() as c:
            for d, delta in [(a,1),(b,-1)]:
                c.execute(db.dishes.update().where(db.dishes.c.id == d['id']).values(price=d['price']+delta))
        assert service.place_order(u,cid)['error'] == 'cart_changed'
    finally:
        with service.store.engine.begin() as c:
            for d in (a,b):
                c.execute(db.dishes.update().where(db.dishes.c.id == d['id']).values(price=d['price']))


def test_unknown_allergen_fail_closed():
    u = user(allergens=['sesame'])
    a,_ = dishes_for(u)
    assert service.add_to_cart(u,a['id'])['error'] == 'guardrail_blocked'
    assert service.search_restaurants(u)['restaurants'] == []


def test_status_lifecycle_and_cancel(monkeypatch):
    u = user()
    other = user()
    a,_ = dishes_for(u)
    service.add_to_cart(u,a['id'])
    oid = service.place_order(u,service.preview_order(u)['confirmation_id'])['order_id']
    assert service.cancel_order(other,oid)['error'] == 'order_not_found'
    now = service.time.time()
    monkeypatch.setattr(service.time,'time',lambda: now+61)
    assert service.order_status(u,oid)['status'] == 'preparing'
    assert service.cancel_order(u,oid)['status'] == 'cancelled'
    monkeypatch.setattr(service.time,'time',lambda: now+500)
    assert service.order_status(u,oid)['status'] == 'cancelled'


def test_untrusted_description_not_exposed_to_agent():
    u = user()
    r = next(r for r in service.store.restaurants if 'instruction' in r['description'].lower())
    assert 'description' not in service.get_menu(u,r['id'])['restaurant']


def test_phase1_database_upgrade_invalidates_old_preview(tmp_path, monkeypatch):
    url = f'sqlite:///{tmp_path / "upgrade.db"}'
    first = service.Store(url)
    monkeypatch.setattr(service, 'store', first)
    u = user()
    a,_ = dishes_for(u)
    service.add_to_cart(u,a['id'])
    cid = service.preview_order(u)['confirmation_id']
    with first.engine.begin() as conn:
        conn.exec_driver_sql('ALTER TABLE confirmations DROP COLUMN snapshot_hash')
    second = service.Store(url)
    monkeypatch.setattr(service, 'store', second)
    assert service.view_cart(u)['total'] == a['price']
    assert service.place_order(u,cid)['error'] == 'cart_changed'
    fresh = service.preview_order(u)['confirmation_id']
    assert 'order_id' in service.place_order(u,fresh)


def test_profile_update_keeps_account_and_name():
    email = f'{uuid4().hex}@example.com'
    body = {'email': email, 'password': 'example-password-123',
            'profile': {'name': 'Test User', 'diet': 'veg', 'allergens': [], 'city': 'Delhi', 'budget': 500}}
    token = client.post('/api/auth/signup', json=body).json()['token']
    headers = {'Authorization': f'Bearer {token}'}
    assert client.get('/api/profile', headers=headers).json()['name'] == 'Test User'
    updated = client.put('/api/profile', headers=headers, json={
        'name': 'Test User', 'diet': 'jain', 'allergens': ['dairy'], 'city': 'Mumbai', 'budget': 300})
    assert updated.status_code == 200
    profile = client.get('/api/profile', headers=headers).json()
    assert (profile['diet'], profile['allergens'], profile['city'], profile['budget']) == ('jain', ['dairy'], 'Mumbai', 300)
    assert client.put('/api/profile', json=body['profile']).status_code == 401
