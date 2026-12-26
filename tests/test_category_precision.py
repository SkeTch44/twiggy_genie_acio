"""Automated category-precision matrix: the user should not have to
hand-test every spelling. 12 categories x 39 spellings (EN/Hinglish/typo, incl.
methaa/meethaa/mitha) x 3 budgets x 4 profiles = 468 searches against the real catalog.

Category words are hard filters: no dessert in spicy, no savoury in
sweet, jain means jain_friendly, high protein means >=15g, low calorie
means <=350 kcal, budget/allergen/diet never violated, top suggestions
are diverse base dishes, and a category with eligible catalog dishes
in budget never returns empty (honest empty only when catalog has none).
"""
from pathlib import Path

import pytest

from backend.app import service

DESSERTS = {'Gulab Jamun', 'Rasmalai', 'Chocolate Brownie',
            'Fruit Custard', 'Peanut Chikki'}
SPICY = {'Schezwan Fried Rice', 'Chilli Paneer', 'Chettinad Chicken',
         'Kadai Paneer', 'Mysore Masala Dosa', 'Kung Pao Chicken',
         'Crab Masala', 'Rogan Josh', 'Prawn Curry', 'Fish Fry',
         'Veg Manchurian', 'Pani Puri', 'Bhel Puri', 'Vada Pav',
         'Pav Bhaji', 'Dabeli', 'Chicken Kathi Roll', 'Sprouts Chaat',
         'Chole Bhature', 'Masala Dosa'}
HEALTHY = {'Quinoa Salad', 'Sprouts Chaat', 'Millet Khichdi',
           'Grilled Chicken Bowl', 'Paneer Tikka Salad'}
LIGHT = {'Quinoa Salad', 'Sprouts Chaat', 'Millet Khichdi',
         'Idli Sambar', 'Paneer Tikka Salad'}
BREAKFAST = {'Idli Sambar', 'Masala Dosa', 'Rava Upma',
             'Aloo Paratha', 'Medu Vada'}
CHINESE = {'Chilli Paneer', 'Veg Hakka Noodles', 'Veg Manchurian',
           'Schezwan Fried Rice', 'Kung Pao Chicken', 'Egg Fried Rice'}
SOUTH_INDIAN = {'Idli Sambar', 'Masala Dosa', 'Mysore Masala Dosa',
                'Rava Upma', 'Medu Vada', 'Lemon Rice',
                'Chettinad Chicken'}
NORTH_INDIAN = {'Paneer Butter Masala', 'Dal Makhani', 'Chole Bhature',
                'Aloo Paratha', 'Jeera Rice', 'Butter Chicken',
                'Kadai Paneer', 'Rogan Josh'}
CONTINENTAL = {'Grilled Chicken Bowl', 'Quinoa Salad',
               'Paneer Tikka Salad'}

# category -> (spellings, predicate on a returned dish dict)
CATEGORIES = {
    'sweet': (('sweet', 'methai', 'meetha', 'methaa', 'meethaa', 'mitha'),
              lambda d: _base(d) in DESSERTS),
    'spicy': (('spicy', 'spiecy', 'teekha'),
              lambda d: _base(d) in SPICY and _base(d) not in DESSERTS),
    'jain': (('jain', 'jain khana', 'jain food'),
             lambda d: d['jain_friendly'] and d['veg_type'] == 'veg'),
    'healthy': (('healthy', 'helthy', 'sehatmand'),
                lambda d: _base(d) in HEALTHY),
    'light': (('light', 'lite', 'halka'),
              lambda d: _base(d) in LIGHT),
    'breakfast': (('breakfast', 'brekfast', 'nashta'),
                  lambda d: _base(d) in BREAKFAST),
    'chinese': (('chinese', 'chainese', 'chines'),
                lambda d: _base(d) in CHINESE),
    'south-indian': (('south indian', 'southindian',
                      'south indian khana'),
                     lambda d: _base(d) in SOUTH_INDIAN),
    'north-indian': (('north indian', 'northindian',
                      'north indian khana'),
                     lambda d: _base(d) in NORTH_INDIAN),
    'continental': (('continental', 'contimental',
                     'continental khana'),
                    lambda d: _base(d) in CONTINENTAL),
    'high-protein': (('high protein', 'protien', 'protein'),
                     lambda d: d['protein_g'] >= 15),
    'low-calorie': (('low calorie', 'low calori', 'kam calorie'),
                    lambda d: d['calories_kcal'] <= 350
                    and _base(d) not in DESSERTS),
}
PROFILES = {
    'unrestricted': dict(diet='nonveg', allergens=[]),
    'veg': dict(diet='veg', allergens=[]),
    'no-dairy': dict(diet='nonveg', allergens=['dairy']),
    'no-peanut': dict(diet='nonveg', allergens=['peanut']),
}
BUDGETS = (100, 200, 300)


def _base(dish):
    return dish['name'].split(' (')[0]


@pytest.fixture(scope='module')
def users():
    return {name: service.store.user_for_token(service.store.create_user(
        {**profile, 'city': 'Delhi', 'budget': 1000000}))
        for name, profile in PROFILES.items()}


def _catalog_has_eligible(category, profile, budget):
    """Independent oracle: any open Delhi dish the category, profile
    and budget all allow? Then search must not return empty."""
    _spellings, predicate = CATEGORIES[category]
    for dish in service.store.dishes:
        restaurant = service.store.r_by_id[dish['restaurant_id']]
        if restaurant['city'] != 'Delhi' or not restaurant['is_open']:
            continue
        if dish['price'] > budget:
            continue
        if set(profile['allergens']) & set(dish['allergens']):
            continue
        if profile['diet'] == 'veg' and dish['veg_type'] != 'veg':
            continue
        kcal, protein_g = service.dish_calories(dish['name'])
        if predicate({**dish, 'calories_kcal': kcal,
                      'protein_g': protein_g}):
            return True
    return False


@pytest.mark.parametrize('profile_name', PROFILES)
@pytest.mark.parametrize('budget', BUDGETS)
@pytest.mark.parametrize('category,query', [
    (category, spelling)
    for category, (spellings, _p) in CATEGORIES.items()
    for spelling in spellings])
def test_category_precision_matrix(users, category, query,
                                   budget, profile_name):
    _spellings, predicate = CATEGORIES[category]
    profile = PROFILES[profile_name]
    result = service.search_restaurants(
        users[profile_name], query, max_price=budget, limit=30)
    dishes = [d for r in result['restaurants']
              for d in r['recommended_dishes']]
    label = f'{query!r} under {budget}, {profile_name}'

    if _catalog_has_eligible(category, profile, budget):
        assert dishes, f'{label}: catalog has eligible dishes, got empty'
    for dish in dishes:
        assert predicate(dish), f"{label}: {dish['name']} breaks category"
        assert dish['price'] <= budget, f"{label}: {dish['name']} over budget"
        assert not set(profile['allergens']) & set(dish['allergens']), \
            f"{label}: {dish['name']} has a profile allergen"
        if profile['diet'] == 'veg':
            assert dish['veg_type'] == 'veg', \
                f"{label}: {dish['name']} is not veg"
    # Diverse top suggestions: deduped like the UI gallery, no repeats;
    # no restaurant recommends the same base dish twice.
    top_bases = list(dict.fromkeys(_base(d) for d in dishes))[:6]
    assert len(top_bases) == len(set(top_bases)), label
    for restaurant in result['restaurants']:
        bases = [_base(d) for d in restaurant['recommended_dishes']]
        assert len(bases) == len(set(bases)), label
    if category == 'high-protein' and dishes:
        # The "high in protein" label is only honest at >=15g.
        assert max(d['protein_g'] for d in dishes) >= 15, label


def test_category_spellings_are_not_named_dishes():
    for spellings, _predicate in CATEGORIES.values():
        for spelling in spellings:
            assert service.dish_availability(spelling) is None, spelling
    # Exact user failing: fuzzy sweet spelling, not a named dish.
    assert service.dish_availability('I WANT EAT METHAA') is None
    assert service.dish_availability(
        'TWIGGY BHAI SOUTH INDIAN HOGA KUCH') is None


def test_ui_routes_categories_to_canonical_query():
    html = (Path(__file__).resolve().parents[1]
            / 'genie-web' / 'index.html').read_text()
    for token in ('sehatmand', 'halka', 'nashta', 'chainese', 'protien',
                  'kam calorie', 'ask.category', 'methaa', 'south indian',
                  'north indian', 'continental'):
        assert token in html, token
