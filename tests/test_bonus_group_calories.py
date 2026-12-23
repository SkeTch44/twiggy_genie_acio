import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import service


def make_user(diet='veg', allergens=None, budget=2000, city='Delhi'):
    token = service.store.create_user(
        {'diet': diet, 'allergens': allergens or [], 'city': city, 'budget': budget})
    return service.store.user_for_token(token)


def eligible_dish(user):
    for r in service.search_restaurants(user, limit=20)['restaurants']:
        menu = service.get_menu(user, r['id'])['menu']
        dish = next((d for d in menu if d['eligible']), None)
        if dish:
            return dish
    raise AssertionError('no eligible dish')


def test_calories_on_menu_and_cart():
    user = make_user()
    dish = eligible_dish(user)
    assert dish['calories_kcal'] > 0 and dish['protein_g'] >= 0
    cart = service.add_to_cart(user, dish['id'], 2)
    assert cart['total_calories_kcal'] == dish['calories_kcal'] * 2
    assert cart['items'][0]['calories_kcal'] == dish['calories_kcal'] * 2


def test_group_order_shared_link_flow():
    host, friend = make_user(), make_user()
    group = service.create_group(host)
    assert group['share_path'].startswith('/?group=')
    dish = eligible_dish(host)
    view = service.add_to_group(friend, group['code'], dish['id'], 2)
    assert view['total'] == dish['price'] * 2
    assert view['items'][0]['added_by'] == friend['id']
    assert view['total_calories_kcal'] == dish['calories_kcal'] * 2
    # Friend cannot check out; host can, into the normal cart flow.
    assert service.checkout_group(friend, group['code'])['error'] == 'host_only'
    cart = service.checkout_group(host, group['code'])
    assert cart['total'] == dish['price'] * 2
    preview = service.preview_order(host)
    assert 'confirmation_id' in preview
    assert service.view_group(host, group['code'])['status'] == 'checked_out'


def test_group_add_respects_each_friends_allergens():
    host = make_user()
    allergic = make_user(allergens=['peanut'])
    group = service.create_group(host)
    peanut = next(d for d in service.store.dishes if 'peanut' in d['allergens'])
    res = service.add_to_group(allergic, group['code'], peanut['id'])
    assert res['error'] == 'guardrail_blocked'
