import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import service, guardrails
from sqlalchemy import update
from backend.app import db


def make_user(budget=100):
    token = service.store.create_user({'diet': 'veg', 'allergens': [], 'city': 'Delhi', 'budget': budget})
    return token, service.store.user_for_token(token)


def test_token_expiry_and_revocation():
    token, user = make_user()
    assert user
    with service.store.engine.begin() as conn:
        conn.execute(update(db.users).where(db.users.c.id == user['id']).values(token_expires_at=time.time() - 1))
    assert service.store.user_for_token(token) is None
    token2, user2 = make_user()
    service.store.revoke_token(user2)
    assert service.store.user_for_token(token2) is None


def test_budget_override_explicit_and_temporary():
    token, user = make_user(budget=100)
    assert not guardrails.check_budget(user, 500)[0]
    service.store.set_budget_override(user, minutes=10)
    refreshed = service.store.user_for_token(token)
    assert refreshed['_budget_override'] is True
    assert guardrails.check_budget(refreshed, 500)[0]


def test_multi_turn_cart_edits():
    # "make it two" then "swap it" at the service layer the agent drives.
    token, user = make_user(budget=2000)
    dish = next(d for d in service.store.dishes
                if service.get_menu(user, d['restaurant_id'])['menu'])
    menu = service.get_menu(user, dish['restaurant_id'])['menu']
    eligible = [d for d in menu if d['eligible']]
    first, second = eligible[0], eligible[1]
    service.add_to_cart(user, first['id'], 1)
    cart = service.add_to_cart(user, first['id'], 2, operation='set_quantity')
    assert cart['items'][0]['qty'] == 2
    cart = service.add_to_cart(user, second['id'], 2, operation='replace',
                               replace_dish_id=first['id'])
    assert cart['items'][0]['dish_id'] == second['id']
    assert 'confirmation_id' in service.preview_order(user)
