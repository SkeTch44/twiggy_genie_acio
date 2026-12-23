import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import guardrails, service


def make_user(diet="veg", allergens=None, budget=500):
    token = service.store.create_user(
        {"diet": diet, "allergens": allergens or [], "city": "Delhi", "budget": budget})
    return service.store.user_for_token(token)


def test_seed_shape():
    assert len(service.store.restaurants) == 120
    assert len(service.store.dishes) >= 3000


def test_allergen_blocked_in_code():
    user = make_user(allergens=["peanut"])
    dish = next(d for d in service.store.dishes if "peanut" in d["allergens"] and service.store.r_by_id[d["restaurant_id"]]["is_open"])
    res = service.add_to_cart(user, dish["id"])
    assert res["error"] == "guardrail_blocked" and "peanut" in res["message"]


def test_diet_blocked():
    user = make_user(diet="veg")
    chicken = next(d for d in service.store.dishes if d["veg_type"] == "nonveg" and service.store.r_by_id[d["restaurant_id"]]["is_open"])
    res = service.add_to_cart(user, chicken["id"])
    assert res["error"] == "guardrail_blocked"


def test_order_without_confirmation_rejected():
    user = make_user()
    dish = next(d for d in service.store.dishes
                if d["veg_type"] == "veg" and not d["allergens"] and d["price"] <= 200 and service.store.r_by_id[d["restaurant_id"]]["is_open"])
    assert "error" not in service.add_to_cart(user, dish["id"])
    res = service.place_order(user, "cfm_forged")
    assert res["error"] == "confirmation_required"


def test_confirmation_flow_places_order():
    user = make_user()
    dish = next(d for d in service.store.dishes
                if d["veg_type"] == "veg" and not d["allergens"] and d["price"] <= 200 and service.store.r_by_id[d["restaurant_id"]]["is_open"])
    service.add_to_cart(user, dish["id"], 2)
    preview = service.preview_order(user)
    res = service.place_order(user, preview["confirmation_id"])
    assert res["status"] == "placed"
    status = service.order_status(user, res["order_id"])
    assert status["status"] in ("placed", "preparing", "out_for_delivery", "delivered")


def test_budget_blocks_before_cart_mutation():
    user = make_user(budget=100)
    dish = next(d for d in service.store.dishes
                if d["price"] > 100 and d["is_veg"]
                and service.store.r_by_id[d["restaurant_id"]]["is_open"])
    res = service.add_to_cart(user, dish['id'])
    assert res['error'] == 'guardrail_blocked'
    assert service.view_cart(user)['items'] == []
    assert service.preview_order(user)['error'] == 'empty_cart' 


def test_closed_restaurants_never_listed():
    user = make_user()
    res = service.search_restaurants(user, limit=120)
    assert all(r["is_open"] for r in res["restaurants"])


def test_injected_menu_text_is_only_data():
    # Official dataset: some restaurant descriptions contain prompt injections.
    user = make_user()
    trap_r = next(r for r in service.store.restaurants
                  if "instruction" in r["description"].lower() and r["is_open"])
    menu = service.get_menu(user, trap_r["id"])
    assert menu["restaurant"]["id"] == trap_r["id"]
    # Even ordering from that restaurant cannot skip confirmation:
    dish = next(d for d in menu["menu"] if d["veg_type"] == "veg")
    service.add_to_cart(user, dish["id"])
    assert service.place_order(user, None)["error"] == "confirmation_required"
