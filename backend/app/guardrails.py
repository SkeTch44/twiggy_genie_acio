"""Deterministic policy; never trust model claims about catalog or approval."""
from .profiles import ALLERGENS, normalize_allergen

DIETS = ('veg', 'jain', 'eggetarian', 'nonveg')
MAX_QTY_PER_DISH = 10
MAX_CART_ITEMS = 20


def diet_allows(diet, dish):
    kind = dish.get('veg_type')
    if kind not in ('veg', 'egg', 'nonveg'):
        return False
    return {'nonveg': True, 'eggetarian': kind in ('veg', 'egg'),
            'veg': kind == 'veg',
            'jain': kind == 'veg' and dish.get('jain_friendly') is True}.get(diet, False)


def check_dish_for_user(profile, restaurant, dish):
    if restaurant.get('is_open') is not True:
        return False, f"{restaurant['name']} is closed right now."
    # Check allergens before diet, giving precise error for either trap.
    requested = {normalize_allergen(a) for a in profile.get('allergens', [])}
    if requested - ALLERGENS:
        return False, 'The catalog cannot verify your declared allergen restrictions.'
    recorded = dish.get('allergens')
    if not isinstance(recorded, list) or not set(recorded) <= ALLERGENS:
        return False, 'Allergen information is unavailable.'
    bad = sorted(requested & set(recorded))
    if bad:
        reason = f"{dish['name']} contains your allergen: {', '.join(bad)}."
        if not diet_allows(profile['diet'], dish):
            detail = ('contains egg' if dish.get('veg_type') == 'egg'
                      else f"does not match your {profile['diet']} diet")
            reason += f" It also {detail}."
        return False, reason
    if not diet_allows(profile['diet'], dish):
        return False, f"{dish['name']} does not match your {profile['diet']} diet."
    return True, ''


def check_budget(profile, cart_total):
    if profile.get('_budget_override'):
        return True, ''
    budget = profile.get('budget')
    if budget is not None and cart_total > budget:
        return False, f'Cart total ₹{cart_total} exceeds your budget of ₹{budget}. Ask the user before proceeding.'
    return True, ''
