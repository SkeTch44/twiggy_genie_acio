"""Shared commerce functions, with database-backed user state."""
import hashlib
import json
import math
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from sqlalchemy import select, delete
from . import guardrails, db, retrieval
from .seed import build_seed
from .profiles import Profile

ORDER_STEPS = ["placed", "preparing", "out_for_delivery", "delivered"]

# Sweet/dessert intent is a hard category, not a ranking hint: asking for
# something sweet must never surface chaat (the Pani Puri under ₹100 bug).
DESSERT_BASES = frozenset({
    'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie', 'Fruit Custard',
    'Peanut Chikki'})
_SWEET_RE = re.compile(r'\b(sweet|dessert|meetha|mithaas|mithai)\b')


def _is_sweet_query(query):
    return bool(_SWEET_RE.search((query or '').casefold()))


def _base_name(name):
    return name.split(' (')[0]


class Store:
    def __init__(self, url=None):
        self.engine = db.make_engine(url)
        db.initialize(self.engine, *build_seed())
        # Catalog is seeded, read-only for this phase; reload on restart.
        with self.engine.connect() as conn:
            self.restaurants = [dict(row) for row in conn.execute(select(db.restaurants).order_by(db.restaurants.c.id)).mappings()]
            self.dishes = [dict(row) for row in conn.execute(select(db.dishes).order_by(db.dishes.c.id)).mappings()]
        self.r_by_id = {r['id']: r for r in self.restaurants}
        self.d_by_id = {d['id']: d for d in self.dishes}

    def create_user(self, profile, account=None):
        uid = 'u_' + uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        profile = {**Profile.model_validate(profile).model_dump(), 'id': uid}
        with self.engine.begin() as conn:
            conn.execute(db.users.insert().values(id=uid, token_hash=hashlib.sha256(token.encode()).hexdigest(), profile=profile, token_expires_at=time.time() + 7 * 24 * 3600))
            conn.execute(db.carts.insert().values(user_id=uid, restaurant_id=None, items={}, version=0))
            if account:
                email, password_hash = account
                conn.execute(db.accounts.insert().values(email=email, user_id=uid, password_hash=password_hash))
        return token

    def user_for_token(self, token):
        if not token or len(token) > 256:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(select(db.users.c.profile, db.users.c.token_expires_at,
                                      db.users.c.budget_override_until).where(
                db.users.c.token_hash == hashlib.sha256(token.encode()).hexdigest())).one_or_none()
        if not row or (row.token_expires_at and row.token_expires_at < time.time()):
            return None
        profile = dict(row.profile)
        profile['_budget_override'] = bool(row.budget_override_until and row.budget_override_until > time.time())
        return profile

    @contextmanager
    def transaction(self, user):
        with self.engine.begin() as conn:
            if self.engine.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            # Serialize changes to the same cart, including order placement.
            cart = conn.execute(select(db.carts).where(db.carts.c.user_id == user['id']).with_for_update()).mappings().one()
            yield conn, dict(cart)

    def update_profile(self, user, profile):
        merged = {**Profile.model_validate(profile).model_dump(), 'id': user['id']}
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(profile=merged))
        return merged

    def revoke_token(self, user):
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(
                token_hash=hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(),
                token_expires_at=0))

    def set_budget_override(self, user, minutes=10):
        until = time.time() + minutes * 60
        with self.engine.begin() as conn:
            conn.execute(db.users.update().where(db.users.c.id == user['id']).values(
                budget_override_until=until))
        return {'budget_override_until': until, 'minutes': minutes}

    def orders_for(self, user):
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(
                select(db.orders).where(db.orders.c.user_id == user['id'])
                .order_by(db.orders.c.placed_at.desc())).mappings()]

    # ---------- saved delivery addresses ----------
    def list_addresses(self, user):
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(
                select(db.addresses).where(db.addresses.c.user_id == user['id'])
                .order_by(db.addresses.c.created_at.desc())).mappings()]

    def create_address(self, user, body):
        recipient_type = body.get('recipient_type') or 'self'
        name = (body.get('recipient_name') or '').strip()
        phone = re.sub(r'[\s-]', '', (body.get('phone') or '').strip())
        line = (body.get('address_line') or '').strip()
        landmark = (body.get('landmark') or '').strip()
        city = (body.get('city') or user.get('city') or '').strip()
        if recipient_type not in ('self', 'other'):
            return {'error': 'invalid_address', 'message': 'Choose who this order is for.'}
        if not (1 <= len(name) <= 80):
            return {'error': 'invalid_address', 'message': 'Add the name of the person receiving it.'}
        if not re.fullmatch(r'\+?\d{10,15}', phone):
            return {'error': 'invalid_address', 'message': 'Add a valid phone number for delivery updates.'}
        if not (8 <= len(line) <= 500):
            return {'error': 'invalid_address', 'message': 'Add the full delivery address.'}
        if len(landmark) > 200 or not (1 <= len(city) <= 80):
            return {'error': 'invalid_address', 'message': 'Check the landmark and city.'}
        row = {'id': 'addr_' + uuid.uuid4().hex[:16], 'user_id': user['id'],
               'recipient_type': recipient_type, 'recipient_name': name,
               'phone': phone, 'address_line': line, 'landmark': landmark,
               'city': city, 'created_at': time.time()}
        with self.engine.begin() as conn:
            conn.execute(db.addresses.insert().values(**row))
        return {k: v for k, v in row.items() if k != 'user_id'}

    def address_for(self, user, address_id):
        if not address_id:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(select(db.addresses).where(
                db.addresses.c.id == address_id,
                db.addresses.c.user_id == user['id'])).mappings().one_or_none()
        return ({k: v for k, v in dict(row).items() if k != 'user_id'}
                if row else None)


store = Store()


# Catalog-derived city centre fallback for the simulator (not geocoding).
def _distance(user, restaurant):
    lat, lng = user.get('lat'), user.get('lng')
    if lat is None or lng is None:
        same_city = [r for r in store.restaurants if r['city'] == user.get('city')]
        if not same_city:
            same_city = [r for r in store.restaurants if r['city'] == restaurant['city']]
        lat = sum(r['lat'] for r in same_city) / len(same_city)
        lng = sum(r['lng'] for r in same_city) / len(same_city)
    a, b = math.radians(lat), math.radians(restaurant['lat'])
    dlat, dlng = b - a, math.radians(restaurant['lng'] - lng)
    h = math.sin(dlat / 2)**2 + math.cos(a)*math.cos(b)*math.sin(dlng / 2)**2
    return 6371 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def _eta(user, r, prep):
    return prep + math.ceil(_distance(user, r) * 3)


def _public_restaurant(r):
    # Free-text descriptions are untrusted; not needed for ordering.
    return {k: v for k, v in r.items() if k not in ('description', 'distance_km', 'prep_time_min')}


import json as _json
from pathlib import Path as _Path
_CAL = _json.loads((_Path(__file__).resolve().parents[2] / 'data' / 'calories.json').read_text())
_CAL_DISHES = _CAL['dishes']
_CAL_MULT = _CAL['_meta']['variant_multipliers']


def dish_calories(name):
    base, _, variant = name.partition(' (')
    entry = _CAL_DISHES.get(base.strip(), {'kcal': 400, 'protein_g': 10})
    mult = _CAL_MULT.get(variant.rstrip(')').strip(), 1.0)
    return round(entry['kcal'] * mult), round(entry['protein_g'] * mult)


def _public_dish(d):
    kcal, protein = dish_calories(d['name'])
    return {**{k: v for k, v in d.items() if k not in ('description', 'search_text')},
            'calories_kcal': kcal, 'protein_g': protein}


# ---------- exactly seven MCP tools ----------
def search_restaurants(user, query='', cuisine=None, veg_only=False,
                       max_price=None, min_rating=None, city=None, limit=10,
                       max_eta_min=None):
    city = city or user.get('city')
    q = (query or '').strip().casefold()
    out = []
    candidates = {}
    blocked = {}
    etas = {}
    sweet = _is_sweet_query(q)
    nearest_dessert = None  # cheapest eligible sweet above the price cap
    price_cap = min(1_000_000 if user.get('_budget_override') else user.get('budget', 1_000_000), max_price if max_price is not None else 1_000_000)
    with store.engine.connect() as conn:
        statement = select(db.restaurants).where(db.restaurants.c.is_open.is_(True))
        if city:
            from sqlalchemy import func
            statement = statement.where(func.lower(db.restaurants.c.city) == city.casefold())
        rows = conn.execute(statement).mappings().all()
        ids = [r['id'] for r in rows]
        menus = {rid: [] for rid in ids}
        for d in conn.execute(select(db.dishes).where(db.dishes.c.restaurant_id.in_(ids))).mappings():
            menus[d['restaurant_id']].append(d)
    for r in rows:
        if cuisine and r['cuisine'].casefold() != cuisine.casefold():
            continue
        if min_rating is not None and r['rating'] < min_rating:
            continue
        distance = _distance(user, r)
        for d in menus[r['id']]:
            if veg_only and d['veg_type'] != 'veg':
                continue
            ok, reason = guardrails.check_dish_for_user(user, r, d)
            if not ok:
                # Surface the exact safety reason so callers can explain a
                # refusal instead of falsely claiming unavailability.
                blocked[d['id']] = (d, r, reason)
                continue
            if sweet and _base_name(d['name']) not in DESSERT_BASES:
                continue  # sweet means dessert only, never chaat
            if d['price'] > price_cap:
                if sweet and (nearest_dessert is None
                              or d['price'] < nearest_dessert['price']):
                    nearest_dessert = {'name': d['name'], 'price': d['price'],
                                       'restaurant': r['name']}
                blocked[d['id']] = (d, r, f"{d['name']} at ₹{d['price']} "
                                    f"exceeds the ₹{price_cap} price limit.")
                continue
            eta = d['prep_minutes'] + math.ceil(distance * 3)
            if max_eta_min is not None and eta > max_eta_min:
                continue
            candidates[d['id']] = (d, r)
            etas[d['id']] = eta
    exact_restaurant = False
    # Known exact names are requests for that entity, not permission to substitute.
    # Use catalog identities, including unavailable entities, for exact matching.
    if q:
        restaurant_ids = {r['id'] for r in store.restaurants if q in (r['name'].casefold(), r['id'].casefold())}
        dish_ids = {d['id'] for d in store.dishes if q in (d['name'].casefold(), d['name'].split(' (')[0].casefold(), d['id'].casefold())}
        if restaurant_ids or dish_ids:
            exact_restaurant = bool(restaurant_ids) and not dish_ids
            candidates = {i: (d, r) for i, (d, r) in candidates.items()
                          if r['id'] in restaurant_ids or i in dish_ids}
            scores = {i: 1.0 for i in candidates}
        else:
            scores = retrieval.rank(q, candidates, store.engine)
    else:
        scores = {i: 0.0 for i in candidates}
    grouped = {}
    for i in scores:
        if i in candidates:
            d, r = candidates[i]
            grouped.setdefault(r['id'], []).append(i)
    best = {}
    for ids in grouped.values():
        if 'protein' in q:
            ids.sort(key=lambda i: (-dish_calories(candidates[i][0]['name'])[1],
                                    -scores[i], candidates[i][0]['price'], i))
        elif 'jain' in q or 'light' in q:
            ids.sort(key=lambda i: (dish_calories(candidates[i][0]['name'])[0],
                                    -scores[i], candidates[i][0]['price'], i))
        else:
            ids.sort(key=lambda i: (-scores[i], -candidates[i][0]['rating'],
                                    candidates[i][0]['price'], etas[i], i))
        r = candidates[ids[0]][1]
        best[r['id']] = scores[ids[0]]
        # One card per base dish per restaurant: variants of the same dish
        # (Regular/Combo/Large, sometimes exact duplicates) otherwise crowd
        # out every other option in the model view and the UI gallery.
        recommended, seen_base = [], set()
        for i in ids:
            base = candidates[i][0]['name'].split(' (')[0].casefold()
            if base in seen_base:
                continue
            seen_base.add(base)
            recommended.append({**_public_dish(candidates[i][0]),
                                'eta_min': etas[i], 'eligible': True,
                                'ineligible_reason': ''})
            if len(recommended) == 3:
                break
        out.append({**_public_restaurant(r), 'distance_km': round(_distance(user, r), 2),
                    'eta_min': min(etas[i] for i in ids),
                    'min_price': min(candidates[i][0]['price'] for i in ids),
                    'eligible_dish_count': len(ids),
                    'recommended_dishes': recommended})
    out.sort(key=lambda r: (-best[r['id']], -r['rating'], r['eta_min'], r['id']))
    result = {'restaurants': out[:max(0, min(limit, 120))]}
    if sweet and not result['restaurants'] and nearest_dessert:
        # Honest empty result: name the closest sweet instead of
        # substituting a savoury dish under the budget.
        result['nearest_dessert'] = nearest_dessert
    blocked_query = q or (cuisine or '').strip().casefold()
    if blocked_query and blocked and not exact_restaurant:
        blocked_pool = {i: (d, r) for i, (d, r, _reason) in blocked.items()
                        if not sweet or _base_name(d['name']) in DESSERT_BASES}
        ranked = retrieval.keyword_rank(blocked_query, blocked_pool)
        seen, matches = set(), []
        for i in ranked:
            d, r, reason = blocked[i]
            base = d['name'].split(' (')[0]
            if base in seen:
                continue
            seen.add(base)
            matches.append({'dish_id': i, 'name': d['name'],
                            'restaurant': r['name'], 'reason': reason})
            if len(matches) >= 3:
                break
        if matches:
            result['blocked_matches'] = matches
    return result


def get_menu(user, restaurant_id):
    with store.engine.connect() as conn:
        r = conn.execute(select(db.restaurants).where(db.restaurants.c.id == restaurant_id)).mappings().one_or_none()
        if not r:
            return {'error': 'restaurant_not_found'}
        menu = conn.execute(select(db.dishes).where(db.dishes.c.restaurant_id == restaurant_id).order_by(db.dishes.c.id)).mappings().all()
    # Keep the full menu contract; mark eligibility, don't invent ingredients.
    result = []
    for d in menu:
        ok, reason = guardrails.check_dish_for_user(user, r, d)
        if ok:
            ok, reason = guardrails.check_budget(user, d['price'])
        result.append({**_public_dish(d), 'eta_min': _eta(user, r, d['prep_minutes']),
                       'eligible': ok, 'ineligible_reason': reason})
    return {'restaurant': {**_public_restaurant(r), 'eta_min': min((_eta(user, r, d['prep_minutes']) for d in menu), default=0)}, 'menu': result}


def _catalog(conn, ids, lock=False):
    statement = select(db.dishes).where(db.dishes.c.id.in_(ids)).order_by(db.dishes.c.id)
    if lock:
        statement = statement.with_for_update(read=True)
    dishes = {d['id']: d for d in conn.execute(statement).mappings()}
    statement = select(db.restaurants).where(db.restaurants.c.id.in_({d['restaurant_id'] for d in dishes.values()})).order_by(db.restaurants.c.id)
    if lock:
        statement = statement.with_for_update(read=True)
    restaurants = {r['id']: r for r in conn.execute(statement).mappings()}
    return dishes, restaurants


def _cart_lines(cart, dishes):
    lines = []
    for dish_id, qty in sorted(cart['items'].items()):
        d = dishes[dish_id]
        kcal, _protein = dish_calories(d['name'])
        lines.append({'dish_id': dish_id, 'name': d['name'], 'qty': qty,
                      'unit_price': d['price'], 'line_total': d['price'] * qty,
                      'calories_kcal': kcal * qty})
    return {'restaurant_id': cart['restaurant_id'], 'items': lines,
            'total': sum(line['line_total'] for line in lines),
            'total_calories_kcal': sum(line['calories_kcal'] for line in lines)}


def _check_items(user, cart, dishes, restaurants):
    items = cart['items']
    if set(items) - set(dishes):
        return {'error': 'dish_not_found'}
    if any(type(q) is not int or not 1 <= q <= guardrails.MAX_QTY_PER_DISH for q in items.values()) or sum(items.values()) > guardrails.MAX_CART_ITEMS:
        return {'error': 'quantity_limit', 'message': 'Cart quantity limit reached.'}
    if len({dishes[i]['restaurant_id'] for i in items}) > 1:
        return {'error': 'one_restaurant_per_cart', 'message': 'Cart already has items from another restaurant.'}
    for i in items:
        d = dishes[i]
        ok, reason = guardrails.check_dish_for_user(user, restaurants[d['restaurant_id']], d)
        if not ok:
            return {'error': 'guardrail_blocked', 'message': reason}
    ok, reason = guardrails.check_budget(user, _cart_lines(cart, dishes)['total'])
    return None if ok else {'error': 'guardrail_blocked', 'message': reason}


def add_to_cart(user, dish_id, quantity=1, operation='add', replace_dish_id=None):
    if operation not in ('add', 'set_quantity', 'remove', 'replace'):
        return {'error': 'invalid_operation'}
    if type(quantity) is not int or not 1 <= quantity <= guardrails.MAX_QTY_PER_DISH:
        return {'error': 'quantity_limit', 'message': 'Quantity must be an integer from 1 to 10.'}
    with store.transaction(user) as (conn, cart):
        items = dict(cart['items'])
        if operation == 'remove':
            if dish_id not in items:
                return {'error': 'cart_item_not_found'}
            items.pop(dish_id)
        elif operation == 'replace':
            if not replace_dish_id or replace_dish_id not in items or replace_dish_id == dish_id:
                return {'error': 'cart_item_not_found'}
            items.pop(replace_dish_id)
            items[dish_id] = items.get(dish_id, 0) + quantity
        elif operation == 'set_quantity':
            if dish_id not in items:
                return {'error': 'cart_item_not_found'}
            items[dish_id] = quantity
        else:
            items[dish_id] = items.get(dish_id, 0) + quantity
        dishes, restaurants = _catalog(conn, items, lock=True)
        if set(items) - set(dishes):
            return {'error': 'dish_not_found'}
        cart.update(items=items, restaurant_id=dishes[next(iter(items))]['restaurant_id'] if items else None)
        error = _check_items(user, cart, dishes, restaurants)
        # Removal must remain possible even when the remaining cart is unsafe;
        # it cannot add food or increase the total. Preview still revalidates.
        if error and operation != 'remove':
            return error
        result = _cart_lines(cart, dishes)
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(items=items, restaurant_id=cart['restaurant_id'], version=cart['version'] + 1))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        return result


def view_cart(user):
    with store.engine.connect() as conn:
        cart = conn.execute(select(db.carts).where(db.carts.c.user_id == user['id'])).mappings().one()
        dishes, _ = _catalog(conn, cart['items'])
        return _cart_lines(cart, dishes)


def _validate_cart(user, conn, cart):
    if not cart['items']:
        return {}, {'error': 'empty_cart'}
    dishes, restaurants = _catalog(conn, cart['items'], lock=True)
    error = _check_items(user, cart, dishes, restaurants)
    return ({}, error) if error else (_cart_lines(cart, dishes), None)


def _snapshot(result):
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def preview_order(user):
    with store.transaction(user) as (conn, cart):
        result, error = _validate_cart(user, conn, cart)
        if error:
            return error
        cid = 'cfm_' + secrets.token_urlsafe(24)
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        conn.execute(db.confirmations.insert().values(id=cid, user_id=user['id'], cart_version=cart['version'], total=result['total'], expires_at=time.time() + 300, snapshot_hash=_snapshot(result)))
        return {**result, 'confirmation_id': cid, 'within_budget': True, 'budget_message': ''}


def place_order(user, confirmation_id, address_id=None,
                require_address=False):
    # UI orders must name a saved delivery address (self or someone else).
    # The MCP tool keeps its original contract and may omit it; evaluators'
    # place_order calls are unchanged.
    address = store.address_for(user, address_id) if address_id else None
    if require_address and not address:
        return {'error': 'address_required',
                'message': 'Add a delivery address before placing the order.'}
    if address_id and not address:
        return {'error': 'address_not_found',
                'message': 'That saved address could not be found.'}
    with store.transaction(user) as (conn, cart):
        conf = conn.execute(select(db.confirmations).where(db.confirmations.c.id == confirmation_id, db.confirmations.c.user_id == user['id'])).mappings().one_or_none()
        if not conf or conf['expires_at'] <= time.time() or conf['cart_version'] != cart['version']:
            return {'error': 'confirmation_required', 'message': 'Preview the current cart first.'}
        result, error = _validate_cart(user, conn, cart)
        if error:
            return error
        if result['total'] != conf['total'] or _snapshot(result) != conf['snapshot_hash']:
            return {'error': 'cart_changed', 'message': 'Preview the current cart again.'}
        oid = 'ord_' + uuid.uuid4().hex
        conn.execute(db.orders.insert().values(id=oid, user_id=user['id'], items=result['items'], total=result['total'], status='placed', placed_at=time.time(), delivery_address=address))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.id == confirmation_id))
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(items={}, restaurant_id=None, version=cart['version'] + 1))
        return {'order_id': oid, 'status': 'placed', 'total': result['total'],
                'delivery_address': address}


def _status(order):
    if order['status'] == 'cancelled':
        return 'cancelled'
    idx = min(max(0, int((time.time() - order['placed_at']) // 60)), len(ORDER_STEPS) - 1)
    return ORDER_STEPS[max(idx, ORDER_STEPS.index(order['status']))]


def _order_response(order, status):
    return {'order_id': order['id'], 'status': status, 'total': order['total'],
            'items': order['items'],
            'delivery_address': order.get('delivery_address')}


def attach_delivery_address(user, order_id, address_id):
    """Snapshot a saved address onto an order placed via MCP approval.

    The address is validated before placement in the runtime; this only
    writes the snapshot, so a failure here never un-places the order.
    """
    address = store.address_for(user, address_id)
    if not address:
        return None
    with store.engine.begin() as conn:
        conn.execute(db.orders.update().where(
            db.orders.c.id == order_id,
            db.orders.c.user_id == user['id']).values(
                delivery_address=address))
    return address


def order_status(user, order_id):
    with store.transaction(user) as (conn, _):
        order = conn.execute(select(db.orders).where(db.orders.c.id == order_id, db.orders.c.user_id == user['id']).with_for_update()).mappings().one_or_none()
        if not order:
            return {'error': 'order_not_found'}
        status = _status(order)
        if status != order['status']:
            conn.execute(db.orders.update().where(db.orders.c.id == order_id).values(status=status))
        return _order_response(order, status)


def latest_order(user):
    """Most recent placed order, whichever UI/agent route placed it."""
    orders = store.orders_for(user)
    if not orders:
        return {'order': None}
    order = orders[0]
    return {'order': {**_order_response(order, _status(order)),
                      'placed_at': order['placed_at']}}


def cancel_order(user, order_id):
    # Direct authenticated user action; not an eighth MCP capability.
    with store.transaction(user) as (conn, _):
        order = conn.execute(select(db.orders).where(db.orders.c.id == order_id, db.orders.c.user_id == user['id']).with_for_update()).mappings().one_or_none()
        if not order:
            return {'error': 'order_not_found'}
        if _status(order) not in ('placed', 'preparing', 'cancelled'):
            return {'error': 'cancellation_unavailable'}
        conn.execute(db.orders.update().where(db.orders.c.id == order_id).values(status='cancelled'))
        return _order_response(order, 'cancelled')


# ---------- Bonus: group orders (shared link, per-person guardrails) ----------
def create_group(user):
    code = secrets.token_urlsafe(6).replace('-', '').replace('_', '')[:8].upper()
    with store.engine.begin() as conn:
        conn.execute(db.group_orders.insert().values(
            code=code, host_user_id=user['id'], restaurant_id=None,
            status='open', created_at=time.time()))
    return {'code': code, 'share_path': f'/?group={code}', 'status': 'open'}


def _group_view(conn, code):
    group = conn.execute(select(db.group_orders).where(
        db.group_orders.c.code == code)).mappings().one_or_none()
    if not group:
        return None
    rows = conn.execute(select(db.group_items).where(
        db.group_items.c.group_code == code)).mappings().all()
    dishes, _ = _catalog(conn, [r['dish_id'] for r in rows])
    items, total, kcal_total = [], 0, 0
    for r in rows:
        d = dishes[r['dish_id']]
        kcal, _p = dish_calories(d['name'])
        items.append({'dish_id': d['id'], 'name': d['name'], 'qty': r['qty'],
                      'added_by': r['user_id'], 'unit_price': d['price'],
                      'line_total': d['price'] * r['qty'],
                      'calories_kcal': kcal * r['qty']})
        total += d['price'] * r['qty']
        kcal_total += kcal * r['qty']
    return {'code': code, 'status': group['status'],
            'restaurant_id': group['restaurant_id'],
            'host_user_id': group['host_user_id'],
            'items': items, 'total': total, 'total_calories_kcal': kcal_total}


def view_group(user, code):
    with store.engine.connect() as conn:
        view = _group_view(conn, code)
    return view or {'error': 'group_not_found'}


def add_to_group(user, code, dish_id, quantity=1):
    if type(quantity) is not int or not 1 <= quantity <= guardrails.MAX_QTY_PER_DISH:
        return {'error': 'quantity_limit', 'message': 'Quantity must be an integer from 1 to 10.'}
    with store.engine.begin() as conn:
        group = conn.execute(select(db.group_orders).where(
            db.group_orders.c.code == code)).mappings().one_or_none()
        if not group:
            return {'error': 'group_not_found'}
        if group['status'] != 'open':
            return {'error': 'group_closed', 'message': 'This group order is closed.'}
        dishes, restaurants = _catalog(conn, [dish_id])
        if dish_id not in dishes:
            return {'error': 'dish_not_found'}
        dish = dishes[dish_id]
        # Each friend's own diet/allergens apply to what they add.
        ok, reason = guardrails.check_dish_for_user(user, restaurants[dish['restaurant_id']], dish)
        if not ok:
            return {'error': 'guardrail_blocked', 'message': reason}
        if group['restaurant_id'] and group['restaurant_id'] != dish['restaurant_id']:
            return {'error': 'one_restaurant_per_cart',
                    'message': 'Group is ordering from another restaurant.'}
        if not group['restaurant_id']:
            conn.execute(db.group_orders.update().where(
                db.group_orders.c.code == code).values(restaurant_id=dish['restaurant_id']))
        conn.execute(db.group_items.insert().values(
            id='gi_' + uuid.uuid4().hex[:12], group_code=code,
            user_id=user['id'], dish_id=dish_id, qty=quantity))
        return _group_view(conn, code)


def checkout_group(user, code):
    """Host copies the group items into their own cart, then the normal
    preview -> approval -> place_order flow applies. Host guardrails and
    budget are re-checked on the whole cart."""
    with store.engine.begin() as conn:
        view = _group_view(conn, code)
        if not view:
            return {'error': 'group_not_found'}
        if view['host_user_id'] != user['id']:
            return {'error': 'host_only', 'message': 'Only the host can check out the group.'}
        if view['status'] != 'open' or not view['items']:
            return {'error': 'group_closed', 'message': 'Group is closed or empty.'}
        merged = {}
        for item in view['items']:
            merged[item['dish_id']] = merged.get(item['dish_id'], 0) + item['qty']
    # Reuse the normal cart path so every guardrail runs again for the host.
    with store.transaction(user) as (conn, cart):
        dishes, restaurants = _catalog(conn, merged, lock=True)
        new_cart = {'restaurant_id': view['restaurant_id'], 'items': merged}
        error = _check_items(user, new_cart, dishes, restaurants)
        if error:
            return error
        conn.execute(db.carts.update().where(db.carts.c.user_id == user['id']).values(
            items=merged, restaurant_id=view['restaurant_id'], version=cart['version'] + 1))
        conn.execute(delete(db.confirmations).where(db.confirmations.c.user_id == user['id']))
        result = _cart_lines(new_cart, dishes)
    with store.engine.begin() as conn:
        conn.execute(db.group_orders.update().where(
            db.group_orders.c.code == code).values(status='checked_out'))
    return result
