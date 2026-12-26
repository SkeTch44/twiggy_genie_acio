"""Typed MCP response contracts. Preserve the existing flat JSON wire format."""
from typing import Literal
from typing_extensions import TypedDict, NotRequired
from pydantic import TypeAdapter, ConfigDict


class Error(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    error: str
    message: NotRequired[str]


class Restaurant(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    eta_min: int


class Dish(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    id: str
    restaurant_id: str
    name: str
    price: int
    veg_type: Literal['veg', 'egg', 'nonveg']
    is_veg: bool
    contains_egg: bool
    jain_friendly: bool
    spice_level: str
    spice_level_num: int
    allergens: list[str]
    prep_minutes: int
    rating: float
    eta_min: int
    distance_km: NotRequired[float]
    travel_minutes: NotRequired[int]
    eligible: bool
    ineligible_reason: str
    calories_kcal: int
    protein_g: int


class SearchRestaurant(Restaurant):
    distance_km: float
    travel_minutes: int
    min_price: int
    eligible_dish_count: int
    recommended_dishes: NotRequired[list[Dish]]


class BlockedMatch(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    dish_id: str
    name: str
    restaurant: str
    reason: str


class NearestDessert(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    name: str
    price: int
    restaurant: str


class Search(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    restaurants: list[SearchRestaurant]
    # Sweet search with nothing in budget: cheapest eligible dessert, so
    # the agent can say so honestly instead of substituting chaat.
    nearest_dessert: NotRequired[NearestDessert]
    # Dishes matching the query but blocked by diet/allergen/budget, with
    # the exact reason — so a refusal can be explained, not hidden.
    blocked_matches: NotRequired[list[BlockedMatch]]


class MenuRestaurant(Restaurant):
    distance_km: float
    travel_minutes: int


class Menu(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    restaurant: MenuRestaurant
    menu: list[Dish]


class CartLine(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    dish_id: str
    name: str
    qty: int
    unit_price: int
    line_total: int
    calories_kcal: int


class Cart(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    restaurant_id: str | None
    items: list[CartLine]
    total: int
    total_calories_kcal: int
    restaurant_name: NotRequired[str]


class DeliveryAddress(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    id: str
    recipient_type: Literal['self', 'other']
    recipient_name: str
    phone: str
    address_line: str
    landmark: str
    city: str
    pincode: NotRequired[str]
    lat: NotRequired[float | None]
    lng: NotRequired[float | None]
    created_at: float
    confirmed_at: NotRequired[float | None]


class Preview(Cart):
    confirmation_id: str
    within_budget: bool
    budget_message: str
    restaurant_name: NotRequired[str]
    restaurant_city: NotRequired[str]
    restaurant_lat: NotRequired[float]
    restaurant_lng: NotRequired[float]
    distance_km: NotRequired[float]
    travel_minutes: NotRequired[int]
    prep_minutes: NotRequired[int]
    eta_min: NotRequired[int]
    delivery_address: NotRequired[DeliveryAddress | None]
    saved_addresses: NotRequired[list[DeliveryAddress]]
    address_required: NotRequired[bool]
    payment_method: NotRequired[str | None]
    payment_required: NotRequired[bool]
    payment_methods: NotRequired[list[str]]


class Order(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', strict=True)
    order_id: str
    status: Literal['placed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled']
    total: int
    delivery_address: NotRequired[DeliveryAddress | None]
    payment_method: NotRequired[str | None]
    restaurant_id: NotRequired[str]
    restaurant_name: NotRequired[str]
    distance_km: NotRequired[float]
    travel_minutes: NotRequired[int]
    eta_min: NotRequired[int]
    remaining_eta_min: NotRequired[int]
    estimated_delivery_at: NotRequired[float]


class OrderStatus(Order):
    items: list[CartLine]


OUTPUTS = {name: TypeAdapter(success | Error) for name, success in {
    'search_restaurants': Search, 'get_menu': Menu, 'add_to_cart': Cart,
    'view_cart': Cart, 'preview_order': Preview, 'place_order': Order,
    'order_status': OrderStatus,
}.items()}


def output_schema(name):
    # MCP outputSchema must describe an object; both branches are flat objects.
    return {'type': 'object', **OUTPUTS[name].json_schema()}


def validate_output(name, data):
    return OUTPUTS[name].validate_python(data, strict=True)
